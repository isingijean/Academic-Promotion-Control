"""Step 1: clean student_year_raw. Raw tables are only read, never changed.
Run after importing the SQL file:  python clean_step1.py
Needs a .env file containing:  DB_URL=mysql+mysqlconnector://USER:PASSWORD@localhost/student_promotion_lo2_lab
"""
import os, re
import numpy as np, pandas as pd

MISSING = {"", "n/a", "unknown", "?", "-"}
RANGES = {"semester_1_avg": (0, 100), "semester_2_avg": (0, 100), "attendance": (0, 100),
          "registered_modules": (1, 30), "passed_modules": (0, 30), "failed_modules": (0, 30),
          "registered_credits": (1, 300), "earned_credits": (0, 300),
          "core_modules_failed": (0, 30), "reassessment_modules": (0, 30), "previous_repeats": (0, 10)}
LABELS = {"PROMOTED": "PROMOTED", "PROMOTE": "PROMOTED", "REPEAT": "REPEAT", "REVIEW": "REVIEW"}
YEARS = {"2025-26": "2025/2026", "2025/26": "2025/2026", "2025/2026": "2025/2026", "2024/2025": "2024/2025"}

def number(value, lo, hi):
    if not isinstance(value, str): return np.nan
    t = value.strip().replace(",", ".").removesuffix("%")
    if not re.fullmatch(r"-?\d+(\.\d+)?", t): return np.nan
    x = float(t)
    return x if lo <= x <= hi else np.nan

def clean(raw):
    df = raw.copy()
    for c in df.columns.drop("raw_id"):
        df[c] = df[c].map(lambda v: None if v is None or pd.isna(v) or str(v).strip().lower() in MISSING else str(v).strip())
    df["student_id"] = df.student_id.str.upper()
    df["academic_year"] = df.academic_year.map(YEARS)
    df["label"] = df.promotion_decision.str.upper().map(LABELS)
    for c, (lo, hi) in RANGES.items():
        df[c] = df[c].map(lambda v: number(v, lo, hi))
        df[c + "_missing_flag"] = df[c].isna().astype(int)

    reason = pd.Series("", index=df.index)
    def flag(mask, text): reason.loc[mask] += text + "; "
    flag(~df.student_id.fillna("").str.fullmatch(r"\d{2}RP\d{5}"), "bad student_id")
    flag(df.academic_year.isna(), "bad academic_year")
    flag(df.label.isna(), "missing or ambiguous label")
    flag(df[["registered_modules", "passed_modules", "failed_modules"]].notna().all(axis=1)
         & (df.passed_modules + df.failed_modules != df.registered_modules), "module counts contradict")
    flag(df.earned_credits > df.registered_credits, "earned credits exceed registered")

    # identical copies: keep one. Same student-year with different content: quarantine all.
    content = [c for c in raw.columns if c != "raw_id"]
    flag(df.duplicated(content), "exact duplicate")
    rest = df[~df.duplicated(content)]
    conflict = rest[rest.duplicated(["student_id", "academic_year"], keep=False)
                    & rest.student_id.notna() & rest.academic_year.notna()].index
    flag(df.index.isin(conflict), "conflicting duplicate")

    bad = reason != ""
    quarantine = raw[bad].assign(reason=reason[bad])
    keep = ["raw_id", "student_id", "academic_year", *RANGES, *[c + "_missing_flag" for c in RANGES], "label"]
    return df.loc[~bad, keep], quarantine

if __name__ == "__main__":
    from dotenv import load_dotenv
    from sqlalchemy import create_engine
    load_dotenv()
    engine = create_engine(os.environ["DB_URL"])
    raw = pd.read_sql("SELECT * FROM student_year_raw", engine)
    good, bad = clean(raw)
    good.to_sql("student_year_clean", engine, if_exists="replace", index=False)
    bad.to_sql("student_year_quarantine", engine, if_exists="replace", index=False)
    print(f"raw={len(raw)} clean={len(good)} quarantined={len(bad)}")
    print(good.label.value_counts())
