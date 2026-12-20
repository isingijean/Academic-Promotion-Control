# Technical Report

## Data quality

The supplied raw training table remains untouched. `clean_step1.py` normalizes identifiers and year/case formats, validates ranges, detects duplicate student-year conflicts, quarantines contradictions, and creates imputation flags only for missing feature values. Target labels are never invented.

The finalized training feature matrix uses a pipeline imputer fitted only inside training folds. A feature transformer computes pass rate, credit-completion rate, semester mean and semester change. Names, fees, gender, IDs, dates and labels are excluded.

## Two databases

`student_promotion_lo2_lab` is read only for model research and cleaning. `student_promotion_deployment` is the operational MySQL database. It contains users, departments, students, modules, enrollments, results, predictions and audit logs.

## Model

The notebook compares a baseline, Logistic Regression, Random Forest, Extra Trees, Gradient Boosting and SVM with group-aware stratified cross-validation. The held-out test set is evaluated once. The selected fitted pipeline is persisted by joblib with feature metadata and test metrics.

Raw model scores are not calibrated probabilities. The output is an advisory historical label and must be reviewed by human academic staff.

## Workflow

Lecturers enter DRAFT or SUBMITTED marks. Submitted records are read-only until HoD returns them. HoD forwards only departmental, submitted records. Registrar and Administrator may run the model only against complete, HoD-forwarded compulsory-module registrations. Registrar confirmation is mandatory before Administrator publication. Student marks and status stay hidden until publication.

## Security and integrity

Passwords are hashed, sessions expire, CSRF is checked, SQL is parameterized, and every route verifies role and ownership. Database constraints cover ranges and enrollment uniqueness. Mark or registration changes invalidate existing recommendations.

## Limitations and ethics

The labels are synthetic. The system must not be presented as an automatic promotion decision. It may have minority-class, group or distribution drift failures. Human appeal and correction mechanisms remain necessary. The deployed sample uses synthetic identities, and production data should follow institutional retention and privacy policies.
