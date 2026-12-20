import hashlib
import json
import os
import secrets
from datetime import timedelta
from functools import wraps

import joblib
import pandas as pd
from dotenv import load_dotenv
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import create_engine, text
from werkzeug.security import check_password_hash, generate_password_hash

from features import BASE, check

load_dotenv()

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY", secrets.token_hex(32)),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
)

DEPLOY_DB_URL = os.getenv("DEPLOY_DB_URL")
if not DEPLOY_DB_URL:
    raise RuntimeError("DEPLOY_DB_URL is required; use student_promotion_deployment")
engine = create_engine(DEPLOY_DB_URL, pool_pre_ping=True)

MODEL_PATH = os.getenv("MODEL_PATH", "promotion_model.joblib")
METADATA_PATH = os.getenv("MODEL_METADATA_PATH", "model_metadata.json")
model = None
metadata = None

def load_model():
    global model, metadata
    if not os.path.isfile(MODEL_PATH):
        raise RuntimeError("Saved model artifact is missing")
    model = joblib.load(MODEL_PATH)
    if not hasattr(model, "predict") or not hasattr(model, "predict_proba"):
        raise RuntimeError("Invalid model artifact")
    if not os.path.isfile(METADATA_PATH):
        raise RuntimeError("Model metadata is missing")
    with open(METADATA_PATH, "r", encoding="utf-8") as f:
        metadata = json.load(f)
    if set(metadata["features"]) != set(BASE):
        raise RuntimeError("Model feature schema does not match the application")

load_model()

# ---------------------------------------------------------------------------
# Marks workflow status constants
# ---------------------------------------------------------------------------
# DRAFT           – Lecturer saved but not yet submitted
# SUBMITTED       – Lecturer submitted to HOD
# HOD_FORWARDED   – HOD verified and forwarded to Registrar
# REGISTRAR_FORWARDED – Registrar verified, ran prediction, forwarded to Admin
# RETURNED        – Returned at any stage (returned_to indicates destination)
# PUBLISHED       – Admin approved; student can see marks
# ---------------------------------------------------------------------------
STATUS_DRAFT = "DRAFT"
STATUS_SUBMITTED = "SUBMITTED"
STATUS_HOD_FORWARDED = "HOD_FORWARDED"
STATUS_REGISTRAR_FORWARDED = "REGISTRAR_FORWARDED"
STATUS_RETURNED = "RETURNED"
STATUS_PUBLISHED = "PUBLISHED"


def prepare_prediction(row):
    prediction = dict(row)
    raw_scores = prediction.get("scores") or {}
    if isinstance(raw_scores, str):
        try:
            raw_scores = json.loads(raw_scores)
        except json.JSONDecodeError:
            raw_scores = {}
    if not isinstance(raw_scores, dict):
        raw_scores = {}
    outcome = str(prediction.get("outcome") or "")
    prediction["score_entries"] = [
        {
            "label": str(label),
            "percentage": round(float(probability) * 100, 1),
            "selected": str(label) == outcome,
        }
        for label, probability in raw_scores.items()
    ]
    prediction["outcome_class"] = outcome.lower().replace(" ", "-")
    return prediction


def group_rows_by_module(rows):
    """Group result rows by (code, title), preserving insertion order."""
    grouped = {}
    for row in rows:
        key = (row["code"], row["title"])
        if key not in grouped:
            grouped[key] = {
                "code": row["code"],
                "title": row["title"],
                "rows": [],
            }
        grouped[key]["rows"].append(dict(row))
    return list(grouped.values())


def audit(action, entity=None, entity_id=None, detail=None):
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO audit_logs (user_id, action, entity, entity_id, detail, ip_address)
            VALUES (:uid, :action, :entity, :eid, :detail, :ip)
        """), {"uid": session.get("user_id"), "action": action, "entity": entity,
               "eid": entity_id, "detail": json.dumps(detail or {}), "ip": request.remote_addr})


def ensure_csrf():
    token = session.get("csrf_token")
    if not token:
        abort(403)
    supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not secrets.compare_digest(token, supplied or ""):
        abort(403)


@app.before_request
def security_defaults():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    if request.method == "POST":
        ensure_csrf()


@app.context_processor
def context():
    return {
        "csrf_token": session.get("csrf_token"),
        "current_user": get_current_user(),
        "notifications": get_notifications(),
    }


def get_current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT * FROM users WHERE id=:id AND active=TRUE"), {"id": uid}
        ).mappings().first()


def get_notifications():
    user = get_current_user()
    if not user:
        return []
    notifications = []
    with engine.connect() as conn:
        role = user["role"]

        if role == "LECTURER":
            rows = conn.execute(text("""
                SELECT r.returned_reason, s.student_id, m.code, r.updated_at
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE m.lecturer_id = :uid AND r.status = 'RETURNED'
                ORDER BY r.updated_at DESC LIMIT 10
            """), {"uid": user["id"]}).mappings().all()
            notifications.extend({
                "title": f"Marks returned: {row['student_id']} - {row['code']}",
                "detail": row["returned_reason"] or "Correction requested",
                "target": "#assigned-marks",
                "kind": "returned",
            } for row in rows)

        elif role == "HOD":
            rows = conn.execute(text("""
                SELECT r.status, s.student_id, m.code, r.updated_at
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE m.department_id = :did
                  AND (r.status = 'SUBMITTED'
                       OR (r.status = 'RETURNED' AND r.returned_to = 'HOD'))
                ORDER BY r.updated_at DESC LIMIT 10
            """), {"did": user["department_id"]}).mappings().all()
            notifications.extend({
                "title": f"{'Marks returned to HoD' if row['status'] == 'RETURNED' else 'Marks submitted'}: {row['student_id']} - {row['code']}",
                "detail": "Review and forward or return these marks",
                "target": "#verify-marks",
                "kind": "returned" if row["status"] == "RETURNED" else "forwarded",
            } for row in rows)

        elif role == "REGISTRAR":
            marks = conn.execute(text("""
                SELECT r.status, r.returned_reason, s.student_id, m.code, r.updated_at
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE r.status = 'HOD_FORWARDED'
                   OR (r.status = 'RETURNED' AND r.returned_to = 'REGISTRAR')
                ORDER BY r.updated_at DESC LIMIT 10
            """)).mappings().all()
            notifications.extend({
                "title": f"{'Marks returned' if row['status'] == 'RETURNED' else 'Marks from HOD'}: {row['student_id']} - {row['code']}",
                "detail": row["returned_reason"] or "Forwarded for Registrar review",
                "target": "#registrar-marks",
                "kind": "returned" if row["status"] == "RETURNED" else "forwarded",
            } for row in marks)
            predictions = conn.execute(text("""
                SELECT p.outcome, p.status, p.reviewer_note, s.student_id, p.run_at
                FROM predictions p
                JOIN students s ON s.id = p.student_id
                WHERE p.status IN ('PENDING', 'RETURNED')
                ORDER BY p.run_at DESC LIMIT 10
            """)).mappings().all()
            notifications.extend({
                "title": f"{'Prediction returned' if row['status'] == 'RETURNED' else 'Prediction ready'}: {row['student_id']}",
                "detail": row["reviewer_note"] or f"Outcome: {row['outcome']}",
                "target": "#recommendations",
                "kind": "returned" if row["status"] == "RETURNED" else "forwarded",
            } for row in predictions)

        elif role == "ADMIN":
            marks = conn.execute(text("""
                SELECT r.status, r.returned_reason, s.student_id, m.code, r.updated_at
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE r.status = 'REGISTRAR_FORWARDED'
                   OR (r.status = 'RETURNED' AND r.returned_to = 'ADMIN')
                ORDER BY r.updated_at DESC LIMIT 10
            """)).mappings().all()
            notifications.extend({
                "title": f"{'Marks returned' if row['status'] == 'RETURNED' else 'Marks from Registrar'}: {row['student_id']} - {row['code']}",
                "detail": row["returned_reason"] or "Forwarded for Admin review",
                "target": "#admin-marks",
                "kind": "returned" if row["status"] == "RETURNED" else "forwarded",
            } for row in marks)
            predictions = conn.execute(text("""
                SELECT p.outcome, p.status, p.reviewer_note, p.justification,
                       s.student_id, p.run_at
                FROM predictions p
                JOIN students s ON s.id = p.student_id
                WHERE p.status = 'CONFIRMED'
                ORDER BY p.run_at DESC LIMIT 10
            """)).mappings().all()
            notifications.extend({
                "title": f"Prediction awaiting approval: {row['student_id']}",
                "detail": f"Outcome: {row['outcome']}",
                "target": "#recommendations",
                "kind": "forwarded",
            } for row in predictions)

        elif role == "STUDENT":
            student = conn.execute(text(
                "SELECT id FROM students WHERE user_id = :uid"
            ), {"uid": user["id"]}).mappings().first()
            if student:
                published = conn.execute(text("""
                    SELECT outcome, approved_at, justification
                    FROM predictions
                    WHERE student_id = :sid AND publication_status = 'PUBLISHED'
                    ORDER BY approved_at DESC LIMIT 5
                """), {"sid": student["id"]}).mappings().all()
                notifications.extend({
                    "title": f"Promotion result published: {row['outcome']}",
                    "detail": row["justification"] or "Your result is now available",
                    "target": "#result",
                    "kind": "forwarded",
                } for row in published)

    return notifications[:20]


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.full_path))
        return fn(*args, **kwargs)
    return wrapper


def roles(*allowed):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_current_user()
            if not user:
                abort(403)
            if user["role"] not in allowed:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        with engine.connect() as conn:
            user = conn.execute(
                text("SELECT * FROM users WHERE username=:u"), {"u": username}
            ).mappings().first()
        if not user or not user["active"] or not check_password_hash(user["password_hash"], password):
            flash("Invalid username or password.", "error")
            audit("LOGIN_FAILED", detail={"username": username})
            return redirect(url_for("login"))
        session.clear()
        session["user_id"] = user["id"]
        session["role"] = user["role"]
        session["csrf_token"] = secrets.token_hex(32)
        session.permanent = True
        audit("LOGIN_SUCCESS")
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    audit("LOGOUT")
    session.clear()
    return redirect(url_for("login"))


@app.route("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return jsonify({"status": "ok", "model": metadata["algorithm"], "model_version": metadata["version"]})
    except Exception as exc:
        return jsonify({"status": "error", "error": str(exc)}), 503


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
@app.route("/")
@login_required
def dashboard():
    user = get_current_user()
    if not user:
        abort(403)
    role = user["role"]

    # ---- STUDENT view ----
    if role == "STUDENT":
        with engine.connect() as conn:
            student = conn.execute(
                text("SELECT * FROM students WHERE user_id=:uid"), {"uid": user["id"]}
            ).mappings().first()
            published = []
            student_modules = []
            eligible_modules = []
            if student:
                published = conn.execute(text("""
                    SELECT p.*, s.student_id FROM predictions p
                    JOIN students s ON s.id = p.student_id
                    WHERE s.user_id = :uid AND p.publication_status = 'PUBLISHED'
                    ORDER BY p.approved_at DESC
                """), {"uid": user["id"]}).mappings().all()
                published = [prepare_prediction(p) for p in published]

                # Student sees their marks per module only after publish
                enrollments = conn.execute(text("""
                    SELECT m.code, m.title, m.credits,
                           r.cat, r.exam, r.attendance, r.final_score, r.status, r.returned_reason
                    FROM enrollments e
                    JOIN modules m ON m.id = e.module_id
                    JOIN students s ON s.id = e.student_id
                    LEFT JOIN results r ON r.enrollment_id = e.id
                    WHERE s.user_id = :uid
                    ORDER BY m.code
                """), {"uid": user["id"]}).mappings().all()
                student_modules = group_rows_by_module(enrollments)

                eligible_modules = conn.execute(text("""
                    SELECT m.* FROM modules m
                    JOIN students s ON s.department_id = m.department_id
                      AND s.level = m.level AND s.academic_year = m.academic_year
                    WHERE s.user_id = :uid
                      AND NOT EXISTS (
                        SELECT 1 FROM enrollments e
                        WHERE e.student_id = s.id AND e.module_id = m.id
                      )
                    ORDER BY m.code
                """), {"uid": user["id"]}).mappings().all()

        return render_template(
            "dashboard.html",
            role=role,
            student=student,
            published=published,
            student_modules=student_modules,
            eligible_modules=eligible_modules,
        )

    # ---- Staff views ----
    with engine.connect() as conn:
        counts = conn.execute(text("""
            SELECT
              (SELECT COUNT(*) FROM users WHERE active=TRUE) users,
              (SELECT COUNT(*) FROM students) students,
              (SELECT COUNT(*) FROM modules) modules,
              (SELECT COUNT(*) FROM predictions WHERE publication_status='NOT_PUBLISHED') pending
        """)).mappings().first()

        departments = conn.execute(text("SELECT * FROM departments ORDER BY name")).mappings().all()
        users_list = conn.execute(
            text("SELECT id, username, role, department_id, active FROM users ORDER BY username")
        ).mappings().all()

        # Role-specific data
        lecturer_modules = []
        hod_modules = []
        modules = []
        registrar_marks = []       # HOD_FORWARDED marks waiting for Registrar (flat)
        registrar_marks_modules = []
        admin_marks = []           # REGISTRAR_FORWARDED marks waiting for Admin (flat)
        admin_marks_modules = []
        predictions = []
        registrar_students = []
        module_prediction_views = []
        audit_logs = []
        mark_changes = []

        if role == "LECTURER":
            lecturer_results = conn.execute(text("""
                SELECT e.id enrollment_id, r.id result_id, r.status,
                       r.cat, r.exam, r.attendance, r.final_score,
                       r.returned_reason, r.returned_to,
                       s.student_id, m.id module_id, m.code, m.title
                FROM enrollments e
                JOIN modules m ON m.id = e.module_id
                JOIN students s ON s.id = e.student_id
                LEFT JOIN results r ON r.enrollment_id = e.id
                WHERE m.lecturer_id = :uid
                ORDER BY m.code, s.student_id
            """), {"uid": user["id"]}).mappings().all()
            lecturer_modules = group_rows_by_module(lecturer_results)

        elif role == "HOD":
            modules = conn.execute(
                text("SELECT * FROM modules WHERE department_id=:did ORDER BY code"),
                {"did": user["department_id"]}
            ).mappings().all()
            hod_results = conn.execute(text("""
                SELECT r.id, r.status, r.cat, r.exam, r.attendance, r.final_score,
                       r.returned_reason, r.returned_to,
                       s.student_id, m.id module_id, m.code, m.title, m.lecturer_id
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE m.department_id = :did
                ORDER BY m.code, s.student_id, r.updated_at DESC
            """), {"did": user["department_id"]}).mappings().all()
            hod_modules = group_rows_by_module(hod_results)

        elif role == "REGISTRAR":
            # Marks HOD has forwarded to Registrar (or returned back to Registrar)
            registrar_marks = conn.execute(text("""
                SELECT r.id, r.status, r.cat, r.exam, r.attendance, r.final_score,
                       r.returned_reason, r.returned_to,
                       s.id student_db_id, s.student_id,
                       m.id module_id, m.code, m.title,
                       (SELECT p.id FROM predictions p
                        WHERE p.student_id = s.id
                          AND p.status IN ('PENDING','CONFIRMED')
                        ORDER BY p.run_at DESC LIMIT 1) pending_prediction_id,
                       (SELECT p.outcome FROM predictions p
                        WHERE p.student_id = s.id
                          AND p.status IN ('PENDING','CONFIRMED')
                        ORDER BY p.run_at DESC LIMIT 1) prediction_outcome,
                       (SELECT p.scores FROM predictions p
                        WHERE p.student_id = s.id
                          AND p.status IN ('PENDING','CONFIRMED')
                        ORDER BY p.run_at DESC LIMIT 1) prediction_scores,
                       (SELECT p.reviewer_note FROM predictions p
                        WHERE p.student_id = s.id
                          AND p.status IN ('PENDING','CONFIRMED')
                        ORDER BY p.run_at DESC LIMIT 1) prediction_note,
                       (SELECT p.status FROM predictions p
                        WHERE p.student_id = s.id
                          AND p.status IN ('PENDING','CONFIRMED')
                        ORDER BY p.run_at DESC LIMIT 1) prediction_status
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE r.status = 'HOD_FORWARDED'
                   OR (r.status = 'RETURNED' AND r.returned_to = 'REGISTRAR')
                ORDER BY s.student_id, m.code
            """)).mappings().all()
            # Enrich each row with parsed confidence %
            processed = []
            for _row in registrar_marks:
                d = dict(_row)
                scores_raw = d.get("prediction_scores")
                top_confidence = None
                if scores_raw:
                    try:
                        scores_dict = json.loads(scores_raw) if isinstance(scores_raw, str) else scores_raw
                        outcome = d.get("prediction_outcome")
                        if outcome and outcome in scores_dict:
                            top_confidence = round(float(scores_dict[outcome]) * 100, 1)
                    except Exception:
                        pass
                d["top_confidence"] = top_confidence
                processed.append(d)
            registrar_marks = processed
            registrar_marks_modules = group_rows_by_module(registrar_marks)

            # All predictions for Registrar to review
            predictions = conn.execute(text("""
                SELECT p.*, s.student_id FROM predictions p
                JOIN students s ON s.id = p.student_id
                ORDER BY p.run_at DESC LIMIT 200
            """)).mappings().all()
            predictions = [prepare_prediction(p) for p in predictions]

            registrar_students = conn.execute(text("""
                SELECT s.*,
                  (SELECT COUNT(*) FROM predictions p
                   WHERE p.student_id = s.id AND p.status = 'CONFIRMED') confirmed_count,
                  (SELECT COUNT(*) FROM enrollments e
                   JOIN results r ON r.enrollment_id = e.id
                   WHERE e.student_id = s.id
                     AND r.status IN ('HOD_FORWARDED','REGISTRAR_FORWARDED')
                  ) forwarded_modules_count
                FROM students s ORDER BY s.student_id
            """)).mappings().all()

            # Module roster for predictions panel
            module_rosters = conn.execute(text("""
                SELECT m.id module_id, m.code, m.title, m.level, m.academic_year,
                       s.id student_db_id, s.student_id,
                       e.id enrollment_id,
                       r.status, r.cat, r.exam, r.attendance, r.final_score, r.returned_reason
                FROM enrollments e
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                LEFT JOIN results r ON r.enrollment_id = e.id
                ORDER BY m.code, s.student_id
            """)).mappings().all()
            module_prediction_views = group_rows_by_module(module_rosters)

        elif role == "ADMIN":
            # Marks the Registrar has forwarded to Admin
            admin_marks = conn.execute(text("""
                SELECT r.id, r.status, r.cat, r.exam, r.attendance, r.final_score,
                       r.returned_reason, r.returned_to,
                       s.id student_db_id, s.student_id,
                       m.id module_id, m.code, m.title,
                       (SELECT p2.id FROM predictions p2
                        WHERE p2.student_id = s.id
                          AND p2.status = 'CONFIRMED'
                        ORDER BY p2.confirmed_at DESC LIMIT 1) confirmed_prediction_id,
                       (SELECT p3.outcome FROM predictions p3
                        WHERE p3.student_id = s.id
                          AND p3.status = 'CONFIRMED'
                        ORDER BY p3.confirmed_at DESC LIMIT 1) registrar_outcome,
                       (SELECT p4.reviewer_note FROM predictions p4
                        WHERE p4.student_id = s.id
                          AND p4.status = 'CONFIRMED'
                        ORDER BY p4.confirmed_at DESC LIMIT 1) registrar_note
                FROM results r
                JOIN enrollments e ON e.id = r.enrollment_id
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                WHERE r.status = 'REGISTRAR_FORWARDED'
                ORDER BY s.student_id, m.code
            """)).mappings().all()
            admin_marks = [dict(r) for r in admin_marks]
            admin_marks_modules = group_rows_by_module(admin_marks)

            # Predictions: Admin sees CONFIRMED ones (Registrar ran prediction + confirmed)
            predictions = conn.execute(text("""
                SELECT p.*, s.student_id FROM predictions p
                JOIN students s ON s.id = p.student_id
                ORDER BY p.run_at DESC LIMIT 200
            """)).mappings().all()
            predictions = [prepare_prediction(p) for p in predictions]

            module_rosters = conn.execute(text("""
                SELECT m.id module_id, m.code, m.title, m.level, m.academic_year,
                       s.id student_db_id, s.student_id,
                       e.id enrollment_id,
                       r.status, r.cat, r.exam, r.attendance, r.final_score, r.returned_reason
                FROM enrollments e
                JOIN students s ON s.id = e.student_id
                JOIN modules m ON m.id = e.module_id
                LEFT JOIN results r ON r.enrollment_id = e.id
                ORDER BY m.code, s.student_id
            """)).mappings().all()
            module_prediction_views = group_rows_by_module(module_rosters)

            audit_logs = conn.execute(
                text("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT 100")
            ).mappings().all()
            mark_changes = conn.execute(text("""
                SELECT mc.*, u.username changed_username, r.returned_reason
                FROM mark_changes mc
                JOIN enrollments e ON e.id = mc.enrollment_id
                JOIN users u ON u.id = mc.changed_by
                LEFT JOIN results r ON r.enrollment_id = e.id
                ORDER BY mc.created_at DESC LIMIT 100
            """)).mappings().all()

    return render_template(
        "dashboard.html",
        role=role,
        counts=counts,
        departments=departments,
        users=users_list,
        modules=modules,
        lecturer_modules=lecturer_modules,
        hod_modules=hod_modules,
        registrar_marks_modules=registrar_marks_modules,
        registrar_marks=registrar_marks,
        admin_marks_modules=admin_marks_modules,
        admin_marks=admin_marks,
        predictions=predictions,
        registrar_students=registrar_students,
        module_prediction_views=module_prediction_views,
        audit_logs=audit_logs,
        mark_changes=mark_changes,
    )


# ---------------------------------------------------------------------------
# Student self-registration for modules
# ---------------------------------------------------------------------------
@app.route("/student/register", methods=["POST"])
@roles("STUDENT")
def register_module():
    user = get_current_user()
    module_id = request.form.get("module_id")
    if not module_id:
        flash("Module not specified.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        student = conn.execute(
            text("SELECT * FROM students WHERE user_id=:uid"), {"uid": user["id"]}
        ).mappings().first()
        if not student:
            abort(403)
        mod = conn.execute(
            text("SELECT * FROM modules WHERE id=:mid"), {"mid": module_id}
        ).mappings().first()
        if not mod or mod["department_id"] != student["department_id"] or mod["level"] != student["level"]:
            flash("You are not eligible for this module.", "error")
            return redirect(url_for("dashboard"))
        try:
            conn.execute(text("""
                INSERT INTO enrollments (student_id, module_id)
                VALUES (:sid, :mid)
            """), {"sid": student["id"], "mid": module_id})
        except Exception:
            flash("Already registered for this module.", "error")
            return redirect(url_for("dashboard"))
    audit("STUDENT_ENROLLED", "module", int(module_id))
    flash("Successfully registered for the module.", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Lecturer: enter and submit marks
# ---------------------------------------------------------------------------
@app.route("/lecturer/results/<int:enrollment_id>", methods=["POST"])
@roles("LECTURER")
def save_result(enrollment_id):
    user = get_current_user()
    cat = request.form.get("cat")
    exam = request.form.get("exam")
    attendance = request.form.get("attendance")
    action = request.form.get("action")
    try:
        cat        = float(cat)        if cat        not in (None, "") else None
        exam       = float(exam)       if exam       not in (None, "") else None
        attendance = float(attendance) if attendance not in (None, "") else None
    except ValueError:
        flash("CAT, SA and Attendance must be numeric.", "error")
        return redirect(url_for("dashboard"))
    if cat is not None and not 0 <= cat <= 40:
        flash("CAT must be between 0 and 40.", "error")
        return redirect(url_for("dashboard"))
    if exam is not None and not 0 <= exam <= 60:
        flash("SA must be between 0 and 60.", "error")
        return redirect(url_for("dashboard"))
    if attendance is not None and not 0 <= attendance <= 100:
        flash("Attendance must be between 0 and 100.", "error")
        return redirect(url_for("dashboard"))
    # Final score = CAT + Exam (attendance is tracked separately, gates promotion via ML)
    final = round(cat + exam, 2) if cat is not None and exam is not None else None

    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id, r.status, r.attendance, e.student_id, m.lecturer_id
            FROM enrollments e
            JOIN modules m ON m.id = e.module_id
            LEFT JOIN results r ON r.enrollment_id = e.id
            WHERE e.id = :eid
        """), {"eid": enrollment_id}).mappings().first()
        if not row or row["lecturer_id"] != user["id"]:
            abort(403)
        if row["status"] not in (None, STATUS_DRAFT, STATUS_RETURNED):
            flash("Submitted marks are read-only until returned to you.", "error")
            return redirect(url_for("dashboard"))
        if action == "submit" and (cat is None or exam is None or attendance is None):
            flash("CAT, SA and Attendance are all required to submit.", "error")
            return redirect(url_for("dashboard"))
        new_status = (
            STATUS_SUBMITTED
            if action == "submit" and cat is not None and exam is not None and attendance is not None
            else STATUS_DRAFT
        )

        old_cat, old_exam, old_att, old_final, old_status = None, None, None, None, None
        if row["id"]:
            old = conn.execute(
                text("SELECT cat, exam, attendance, final_score, status FROM results WHERE id=:rid"),
                {"rid": row["id"]}
            ).mappings().first()
            old_cat, old_exam, old_att = old["cat"], old["exam"], old["attendance"]
            old_final, old_status = old["final_score"], old["status"]
            conn.execute(text("""
                UPDATE results
                SET cat=:cat, exam=:exam, attendance=:att,
                    final_score=:final, status=:status,
                    submitted_by=:uid,
                    submitted_at=CASE WHEN :status='SUBMITTED' THEN CURRENT_TIMESTAMP ELSE submitted_at END,
                    returned_to=NULL
                WHERE id=:rid
            """), {"cat": cat, "exam": exam, "att": attendance, "final": final,
                   "status": new_status, "uid": user["id"], "rid": row["id"]})
        else:
            result = conn.execute(text("""
                INSERT INTO results
                  (enrollment_id, cat, exam, attendance, final_score, status, submitted_by, submitted_at)
                VALUES (:eid, :cat, :exam, :att, :final, :status, :uid,
                        CASE WHEN :status='SUBMITTED' THEN CURRENT_TIMESTAMP ELSE NULL END)
            """), {"eid": enrollment_id, "cat": cat, "exam": exam, "att": attendance,
                   "final": final, "status": new_status, "uid": user["id"]})
            row = dict(row)
            row["id"] = result.lastrowid

        conn.execute(text("""
            INSERT INTO mark_changes
              (enrollment_id, changed_by,
               old_cat, old_exam, old_attendance, old_final_score, old_status,
               new_cat, new_exam, new_attendance, new_final_score, new_status,
               reason)
            VALUES (:eid, :uid, :oc, :oe, :oa, :of, :os, :nc, :ne, :na, :nf, :ns, :reason)
        """), {"eid": enrollment_id, "uid": user["id"],
               "oc": old_cat, "oe": old_exam, "oa": old_att, "of": old_final, "os": old_status,
               "nc": cat, "ne": exam, "na": attendance, "nf": final, "ns": new_status,
               "reason": f"CAT/SA/attendance updated: {old_cat}/{old_exam}/{old_att} → {cat}/{exam}/{attendance}"})
        invalidate_predictions(row["student_id"], conn=conn)

    audit("RESULT_" + new_status, "result", enrollment_id,
          {"cat": cat, "exam": exam, "attendance": attendance})
    flash("Result saved." if new_status == STATUS_DRAFT else "Result submitted to HOD.", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# HOD: verify marks and forward to Registrar (or return to Lecturer)
# ---------------------------------------------------------------------------
@app.route("/hod/results/<int:result_id>/<action>", methods=["POST"])
@roles("HOD")
def hod_result_action(result_id, action):
    if action not in ("forward", "return"):
        abort(404)
    user = get_current_user()
    reason = (request.form.get("reason") or "").strip()
    if action == "return" and not reason:
        flash("A correction reason is required.", "error")
        return redirect(url_for("dashboard"))

    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id, r.status, r.returned_to, e.student_id, m.department_id, m.hod_id
            FROM results r
            JOIN enrollments e ON e.id = r.enrollment_id
            JOIN modules m ON m.id = e.module_id
            WHERE r.id = :rid
        """), {"rid": result_id}).mappings().first()
        if not row or row["department_id"] != user["department_id"] or row["hod_id"] != user["id"]:
            abort(403)

        # HOD can act on SUBMITTED marks or RETURNED-to-HOD marks
        actionable = (
            row["status"] == STATUS_SUBMITTED or
            (row["status"] == STATUS_RETURNED and row["returned_to"] == "HOD")
        )
        if not actionable:
            flash("Only submitted or returned-to-HOD marks can be reviewed.", "error")
            return redirect(url_for("dashboard"))

        if action == "forward":
            # HOD forwards to Registrar: status becomes HOD_FORWARDED
            conn.execute(text("""
                UPDATE results
                SET status='HOD_FORWARDED', verified_by=:uid,
                    hod_forwarded_at=CURRENT_TIMESTAMP,
                    returned_reason=NULL, returned_to=NULL,
                    forwarded_by_role='HOD'
                WHERE id=:rid
            """), {"uid": user["id"], "rid": result_id})
        else:
            # HOD returns to Lecturer
            conn.execute(text("""
                UPDATE results
                SET status='RETURNED', returned_reason=:reason,
                    returned_to='LECTURER', verified_by=:uid,
                    submitted_at=NULL
                WHERE id=:rid
            """), {"reason": reason, "uid": user["id"], "rid": result_id})
            conn.execute(text("""
                UPDATE mark_changes SET reason=:reason
                WHERE enrollment_id=(
                    SELECT enrollment_id FROM results WHERE id=:rid
                )
                ORDER BY id DESC LIMIT 1
            """), {"reason": reason, "rid": result_id})
        invalidate_predictions(row["student_id"], conn=conn)

    audit("HOD_" + action.upper(), "result", result_id, {"reason": reason})
    flash("HOD decision recorded." if action == "forward" else "Marks returned to Lecturer.", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Registrar: review HOD-forwarded marks, run prediction, then forward to Admin
# ---------------------------------------------------------------------------
@app.route("/registrar/results/<int:result_id>/<action>", methods=["POST"])
@roles("REGISTRAR")
def registrar_result_action(result_id, action):
    if action not in ("forward", "return"):
        abort(404)
    reason = (request.form.get("reason") or "").strip()
    if action == "return" and not reason:
        flash("A correction reason is required.", "error")
        return redirect(url_for("dashboard"))

    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id, r.status, r.returned_to, e.student_id
            FROM results r
            JOIN enrollments e ON e.id = r.enrollment_id
            WHERE r.id = :rid
        """), {"rid": result_id}).mappings().first()
        if not row:
            abort(404)

        actionable = (
            row["status"] == STATUS_HOD_FORWARDED or
            (row["status"] == STATUS_RETURNED and row["returned_to"] == "REGISTRAR")
        )
        if not actionable:
            flash("Only HOD-forwarded or returned-to-Registrar marks can be reviewed.", "error")
            return redirect(url_for("dashboard"))

        if action == "forward":
            # Registrar must have already run a prediction on this student.
            # Check that a PENDING prediction exists for this student.
            pending_pred = conn.execute(text("""
                SELECT id FROM predictions
                WHERE student_id=:sid AND status='PENDING'
                ORDER BY run_at DESC LIMIT 1
            """), {"sid": row["student_id"]}).mappings().first()
            if not pending_pred:
                flash(
                    "Run the prediction for this student before forwarding to Admin. "
                    "Go to the Predictions panel, select the student and click 'Run prediction'.",
                    "error"
                )
                return redirect(url_for("dashboard"))

            conn.execute(text("""
                UPDATE results
                SET status='REGISTRAR_FORWARDED',
                    registrar_forwarded_at=CURRENT_TIMESTAMP,
                    returned_reason=NULL, returned_to=NULL,
                    forwarded_by_role='REGISTRAR'
                WHERE id=:rid
            """), {"rid": result_id})
        else:
            # Registrar returns to HOD
            conn.execute(text("""
                UPDATE results
                SET status='RETURNED', returned_reason=:reason,
                    returned_to='HOD', submitted_at=NULL
                WHERE id=:rid
            """), {"reason": reason, "rid": result_id})
        invalidate_predictions(row["student_id"], conn=conn)

    audit("REGISTRAR_RESULT_" + action.upper(), "result", result_id, {"reason": reason})
    flash(
        "Marks forwarded to Admin for final verification." if action == "forward"
        else "Marks returned to HOD for correction.",
        "success"
    )
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Admin: run own prediction, compare with Registrar's, publish or return
# ---------------------------------------------------------------------------
@app.route("/admin/results/<int:result_id>/return", methods=["POST"])
@roles("ADMIN")
def admin_return_result(result_id):
    """Admin sends marks back to Registrar for correction."""
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash("A correction reason is required.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id, r.status, e.student_id
            FROM results r
            JOIN enrollments e ON e.id = r.enrollment_id
            WHERE r.id = :rid
        """), {"rid": result_id}).mappings().first()
        if not row or row["status"] != STATUS_REGISTRAR_FORWARDED:
            flash("Only Registrar-forwarded marks can be returned.", "error")
            return redirect(url_for("dashboard"))
        conn.execute(text("""
            UPDATE results
            SET status='RETURNED', returned_reason=:reason,
                returned_to='REGISTRAR', submitted_at=NULL
            WHERE id=:rid
        """), {"reason": reason, "rid": result_id})
        invalidate_predictions(row["student_id"], conn=conn)
    audit("ADMIN_RESULT_RETURN", "result", result_id, {"reason": reason})
    flash("Marks returned to Registrar for correction.", "success")
    return redirect(url_for("dashboard"))


@app.route("/admin/results/<int:result_id>/revert", methods=["POST"])
@roles("ADMIN")
def admin_revert_result(result_id):
    """Admin reverts marks back to HOD_FORWARDED (undoes Registrar's forwarding)."""
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash("A reason is required to revert marks.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id, r.status, e.student_id
            FROM results r
            JOIN enrollments e ON e.id = r.enrollment_id
            WHERE r.id = :rid
        """), {"rid": result_id}).mappings().first()
        if not row or row["status"] != STATUS_REGISTRAR_FORWARDED:
            flash("Only Registrar-forwarded marks can be reverted.", "error")
            return redirect(url_for("dashboard"))
        conn.execute(text("""
            UPDATE results
            SET status='RETURNED', returned_reason=:reason,
                returned_to='REGISTRAR', submitted_at=NULL
            WHERE id=:rid
        """), {"reason": reason, "rid": result_id})
        invalidate_predictions(row["student_id"], conn=conn)
    audit("ADMIN_RESULT_REVERT", "result", result_id, {"reason": reason})
    flash("Marks reverted to Registrar. They must re-review and re-forward.", "success")
    return redirect(url_for("dashboard"))


@app.route("/admin/results/<int:result_id>/publish", methods=["POST"])
@roles("ADMIN")
def admin_publish_result(result_id):
    """Admin independently re-predicts and publishes the forwarded marks."""
    justification = (request.form.get("justification") or "").strip()
    if not justification:
        flash("A decision justification is required to publish.", "error")
        return redirect(url_for("dashboard"))

    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT r.id, r.status, e.student_id
            FROM results r
            JOIN enrollments e ON e.id = r.enrollment_id
            WHERE r.id = :rid
        """), {"rid": result_id}).mappings().first()
        if not row or row["status"] != STATUS_REGISTRAR_FORWARDED:
            flash("Only Registrar-forwarded marks can be published.", "error")
            return redirect(url_for("dashboard"))

        student_id = row["student_id"]

        # Compare with the latest Registrar prediction when available, but do not block Admin.
        reg_pred = conn.execute(text("""
            SELECT id, outcome, input_hash, reviewer_note
            FROM predictions
            WHERE student_id = :sid AND status = 'CONFIRMED'
            ORDER BY confirmed_at DESC LIMIT 1
        """), {"sid": student_id}).mappings().first()

        try:
            current_row = build_live_features(student_id, conn)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("dashboard"))

        current_hash = hashlib.sha256(
            json.dumps(current_row, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        # Run and publish an independent Admin prediction.
        X = pd.DataFrame([current_row])[BASE]
        admin_outcome = str(model.predict(X)[0])
        admin_proba = model.predict_proba(X)[0]
        admin_scores = {str(c): float(p) for c, p in zip(model.classes_, admin_proba)}

        invalidate_predictions(student_id, conn=conn)
        conn.execute(text("""
            INSERT INTO predictions
              (student_id, model_version, input_hash, input_snapshot, scores, outcome,
               status, run_by, publication_status, approved_by, approved_at, justification)
            VALUES (:sid, :version, :hash, :snapshot, :scores, :outcome,
                    'PUBLISHED', :uid, 'PUBLISHED', :uid, CURRENT_TIMESTAMP, :justification)
        """), {
            "sid": student_id,
            "version": metadata["version"],
            "hash": current_hash,
            "snapshot": json.dumps(current_row),
            "scores": json.dumps(admin_scores),
            "outcome": admin_outcome,
            "uid": get_current_user()["id"],
            "justification": justification,
        })

        registrar_outcome = reg_pred["outcome"] if reg_pred else None
        outcomes_match = (
            registrar_outcome is not None and admin_outcome == registrar_outcome
        )

        # Publish ALL REGISTRAR_FORWARDED results for this student
        conn.execute(text("""
            UPDATE results r
            JOIN enrollments e ON e.id = r.enrollment_id
            SET r.status='PUBLISHED'
            WHERE e.student_id = :sid AND r.status = 'REGISTRAR_FORWARDED'
        """), {"sid": student_id})

    if registrar_outcome is None:
        match_msg = f"Admin independently predicted {admin_outcome}; marks and result published."
    else:
        match_msg = (
            f"Registrar outcome ({registrar_outcome}) and Admin outcome ({admin_outcome}) match ✓"
            if outcomes_match
            else f"Outcomes differ — Registrar: {registrar_outcome}, Admin: {admin_outcome}. "
                 f"Marks published with Admin justification."
        )
    audit("ADMIN_PUBLISH", "result", result_id,
          {"admin_outcome": admin_outcome, "registrar_outcome": registrar_outcome,
           "match": outcomes_match})
    flash(f"Marks published. {match_msg}", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# HOD: module management
# ---------------------------------------------------------------------------
@app.route("/hod/modules", methods=["POST"])
@roles("HOD")
def create_module():
    user = get_current_user()
    code = request.form.get("code", "").strip().upper()
    title = request.form.get("title", "").strip()
    try:
        credits = int(request.form.get("credits", ""))
        level = int(request.form.get("level", ""))
        lecturer_id = int(request.form["lecturer_id"])
    except (KeyError, ValueError, TypeError):
        flash("Credits, level and lecturer must be valid.", "error")
        return redirect(url_for("dashboard"))
    academic_year = request.form.get("academic_year", "").strip()
    compulsory = request.form.get("compulsory") == "on"
    if not code or not title or credits < 0 or not academic_year:
        flash("Invalid module fields.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        lecturer = conn.execute(text("""
            SELECT id, role, department_id, active FROM users WHERE id=:uid
        """), {"uid": lecturer_id}).mappings().first()
        if not lecturer or not lecturer["active"] or lecturer["role"] != "LECTURER" \
                or lecturer["department_id"] != user["department_id"]:
            flash("Choose an active lecturer assigned to this department.", "error")
            return redirect(url_for("dashboard"))
        try:
            result = conn.execute(text("""
                INSERT INTO modules (code, title, credits, level, academic_year,
                                     department_id, lecturer_id, hod_id, compulsory)
                VALUES (:code, :title, :credits, :level, :year, :dept, :lecturer, :hod, :compulsory)
            """), {"code": code, "title": title, "credits": credits, "level": level,
                   "year": academic_year, "dept": user["department_id"],
                   "lecturer": lecturer_id, "hod": user["id"], "compulsory": compulsory})
            mid = result.lastrowid
        except Exception:
            flash("Module code and academic year must be unique.", "error")
            return redirect(url_for("dashboard"))
    audit("MODULE_CREATED", "module", mid)
    flash("Module created and lecturer assigned.", "success")
    return redirect(url_for("dashboard"))


@app.route("/hod/modules/<int:module_id>", methods=["POST"])
@roles("HOD")
def update_module(module_id):
    user = get_current_user()
    code = request.form.get("code", "").strip().upper()
    title = request.form.get("title", "").strip()
    try:
        credits = int(request.form["credits"])
        level = int(request.form["level"])
        lecturer_id = int(request.form["lecturer_id"])
    except (KeyError, ValueError):
        flash("Module credits, level and lecturer must be valid.", "error")
        return redirect(url_for("dashboard"))
    academic_year = request.form.get("academic_year", "").strip()
    compulsory = request.form.get("compulsory") == "on"
    with engine.begin() as conn:
        mod = conn.execute(
            text("SELECT * FROM modules WHERE id=:mid"), {"mid": module_id}
        ).mappings().first()
        if not mod or mod["department_id"] != user["department_id"]:
            abort(403)
        lecturer = conn.execute(text("""
            SELECT id, role, department_id, active FROM users WHERE id=:uid
        """), {"uid": lecturer_id}).mappings().first()
        if not lecturer or not lecturer["active"] or lecturer["role"] != "LECTURER" \
                or lecturer["department_id"] != user["department_id"]:
            flash("Choose an active lecturer assigned to this department.", "error")
            return redirect(url_for("dashboard"))
        try:
            conn.execute(text("""
                UPDATE modules SET code=:code, title=:title, credits=:credits,
                  level=:level, academic_year=:year, lecturer_id=:lecturer,
                  compulsory=:compulsory
                WHERE id=:mid
            """), {"code": code, "title": title, "credits": credits, "level": level,
                   "year": academic_year, "lecturer": lecturer_id,
                   "compulsory": compulsory, "mid": module_id})
        except Exception:
            flash("Module code and academic year must be unique.", "error")
            return redirect(url_for("dashboard"))
        invalidate_predictions_for_module(module_id, conn)
    audit("MODULE_UPDATED", "module", module_id)
    flash("Module updated.", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Registrar: student management
# ---------------------------------------------------------------------------
@app.route("/registrar/students", methods=["POST"])
@roles("REGISTRAR")
def create_student():
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    student_id_val = (request.form.get("student_id") or "").strip().upper()
    try:
        department_id = int(request.form["department_id"])
        level = int(request.form["level"])
        previous_repeats = int(request.form.get("previous_repeats", "0"))
    except (KeyError, ValueError, TypeError):
        flash("Department, level and repeat count must be valid.", "error")
        return redirect(url_for("dashboard"))
    academic_year = (request.form.get("academic_year") or "").strip()
    semester_1 = request.form.get("semester_1_avg")
    semester_2 = request.form.get("semester_2_avg")
    attendance = request.form.get("attendance")
    if len(password) < 8 or not username or not student_id_val or not academic_year:
        flash("Username, password, student identifier and academic year are required.", "error")
        return redirect(url_for("dashboard"))
    if previous_repeats < 0:
        flash("Previous repeats cannot be negative.", "error")
        return redirect(url_for("dashboard"))
    if any(v is not None and v != "" for v in (semester_1, semester_2, attendance)):
        try:
            semester_1 = float(semester_1) if semester_1 not in (None, "") else None
            semester_2 = float(semester_2) if semester_2 not in (None, "") else None
            attendance = float(attendance) if attendance not in (None, "") else None
        except ValueError:
            flash("Semester averages and attendance must be numeric.", "error")
            return redirect(url_for("dashboard"))
        if (semester_1 is not None and not 0 <= semester_1 <= 100) or \
           (semester_2 is not None and not 0 <= semester_2 <= 100) or \
           (attendance is not None and not 0 <= attendance <= 100):
            flash("Academic averages and attendance must be between 0 and 100.", "error")
            return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        try:
            result = conn.execute(text("""
                INSERT INTO users (username, password_hash, role, department_id, active)
                VALUES (:username, :password, 'STUDENT', :department, TRUE)
            """), {"username": username, "password": generate_password_hash(password),
                   "department": department_id})
            uid = result.lastrowid
            result = conn.execute(text("""
                INSERT INTO students
                  (user_id, student_id, department_id, level, academic_year,
                   semester_1_avg, semester_2_avg, attendance, previous_repeats)
                VALUES (:uid, :student_id, :department, :level, :year,
                        :semester_1, :semester_2, :attendance, :previous_repeats)
            """), {"uid": uid, "student_id": student_id_val, "department": department_id,
                   "level": level, "year": academic_year,
                   "semester_1": semester_1, "semester_2": semester_2,
                   "attendance": attendance, "previous_repeats": previous_repeats})
            sid = result.lastrowid
        except Exception:
            flash("The username or student identifier already exists.", "error")
            return redirect(url_for("dashboard"))
    audit("STUDENT_CREATED", "student", sid)
    flash("Student account and record created.", "success")
    return redirect(url_for("dashboard"))


@app.route("/registrar/students/<int:student_id>/summary", methods=["POST"])
@roles("REGISTRAR")
def update_student_summary(student_id):
    try:
        semester_1 = float(request.form["semester_1_avg"])
        semester_2 = float(request.form["semester_2_avg"])
        attendance = float(request.form["attendance"])
        previous_repeats = int(request.form["previous_repeats"])
    except (KeyError, ValueError):
        flash("All summary fields must be numeric.", "error")
        return redirect(url_for("dashboard"))
    if not (0 <= semester_1 <= 100 and 0 <= semester_2 <= 100 and 0 <= attendance <= 100) \
            or previous_repeats < 0:
        flash("Invalid semester summary or repeat count.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE students
            SET semester_1_avg=:s1, semester_2_avg=:s2,
                attendance=:att, previous_repeats=:rep
            WHERE id=:sid
        """), {"s1": semester_1, "s2": semester_2, "att": attendance,
               "rep": previous_repeats, "sid": student_id})
        invalidate_predictions(student_id, conn=conn)
    audit("STUDENT_SUMMARY_UPDATED", "student", student_id)
    flash("Student summary updated; predictions marked stale.", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Admin: user management
# ---------------------------------------------------------------------------
@app.route("/admin/users", methods=["POST"])
@roles("ADMIN")
def create_user():
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    role_val = request.form.get("role", "")
    department_id = request.form.get("department_id") or None
    if role_val not in ("ADMIN", "REGISTRAR", "LECTURER", "HOD", "STUDENT") or len(password) < 8:
        flash("A valid role and password of at least 8 characters are required.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        try:
            result = conn.execute(text("""
                INSERT INTO users (username, password_hash, role, department_id, active)
                VALUES (:username, :password, :role, :department, TRUE)
            """), {"username": username, "password": generate_password_hash(password),
                   "role": role_val, "department": department_id})
            uid = result.lastrowid
        except Exception:
            flash("Username already exists or account is invalid.", "error")
            return redirect(url_for("dashboard"))
    audit("USER_CREATED", "user", uid)
    flash("User account created.", "success")
    return redirect(url_for("dashboard"))


@app.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@roles("ADMIN")
def toggle_user(user_id):
    if user_id == get_current_user()["id"]:
        flash("You cannot deactivate your own account while logged in.", "error")
        return redirect(url_for("dashboard"))
    with engine.begin() as conn:
        conn.execute(text("UPDATE users SET active=NOT active WHERE id=:uid"), {"uid": user_id})
    audit("USER_TOGGLED", "user", user_id)
    flash("User status updated.", "success")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Prediction pipeline helpers
# ---------------------------------------------------------------------------
def invalidate_predictions(student_id, conn=None):
    sql = """
        UPDATE predictions
        SET status='STALE', publication_status='NOT_PUBLISHED'
        WHERE student_id=:sid
          AND status IN ('PENDING','CONFIRMED','PUBLISHED')
    """
    if conn is not None:
        conn.execute(text(sql), {"sid": student_id})
    else:
        with engine.begin() as active:
            active.execute(text(sql), {"sid": student_id})


def invalidate_predictions_for_module(module_id, conn):
    student_ids = conn.execute(text("""
        SELECT DISTINCT e.student_id FROM enrollments e WHERE e.module_id=:mid
    """), {"mid": module_id}).scalars().all()
    for student_id in student_ids:
        invalidate_predictions(student_id, conn=conn)


def build_live_features(student_id, conn):
    """Build prediction feature dict from current DB state.
    Requires all compulsory modules to have status HOD_FORWARDED or higher.
    """
    student = conn.execute(
        text("SELECT * FROM students WHERE id=:sid"), {"sid": student_id}
    ).mappings().first()
    if not student:
        raise ValueError("Student record not found")
    missing = [name for name, value in (
        ("semester_1_avg", student["semester_1_avg"]),
        ("semester_2_avg", student["semester_2_avg"]),
        ("attendance", student["attendance"]),
    ) if value is None]
    if missing:
        raise ValueError("Missing academic fields: " + ", ".join(missing))

    curriculum = conn.execute(text("""
        SELECT m.id, m.code FROM modules m
        WHERE m.department_id=:dept AND m.level=:level
          AND m.academic_year=:year AND m.compulsory=TRUE
        ORDER BY m.code
    """), {"dept": student["department_id"], "level": student["level"],
           "year": student["academic_year"]}).mappings().all()
    if not curriculum:
        raise ValueError("No compulsory curriculum modules are configured")

    registered_ids = set(conn.execute(text("""
        SELECT m.id FROM enrollments e JOIN modules m ON m.id=e.module_id
        WHERE e.student_id=:sid
    """), {"sid": student_id}).scalars().all())
    missing_reg = [m["code"] for m in curriculum if m["id"] not in registered_ids]
    if missing_reg:
        raise ValueError("Student is not registered for compulsory modules: " + ", ".join(missing_reg))

    compulsory = conn.execute(text("""
        SELECT m.id, m.code, m.credits, e.id enrollment_id,
               r.status, r.cat, r.exam, r.attendance, r.final_score
        FROM enrollments e
        JOIN modules m ON m.id = e.module_id
        LEFT JOIN results r ON r.enrollment_id = e.id
        WHERE e.student_id=:sid AND m.compulsory=TRUE
          AND m.department_id=:dept AND m.level=:level AND m.academic_year=:year
    """), {"sid": student_id, "dept": student["department_id"],
           "level": student["level"], "year": student["academic_year"]}).mappings().all()

    # Accept marks at any forwarded stage (HOD_FORWARDED, REGISTRAR_FORWARDED, PUBLISHED)
    accepted_statuses = {STATUS_HOD_FORWARDED, STATUS_REGISTRAR_FORWARDED, STATUS_PUBLISHED}
    for item in compulsory:
        if item["status"] not in accepted_statuses:
            raise ValueError(f"Marks for {item['code']} have not been forwarded by HOD yet.")
        if item["cat"] is None or item["exam"] is None or item["final_score"] is None:
            raise ValueError("Missing official marks: " + item["code"])
        if not 0 <= float(item["cat"]) <= 40:
            raise ValueError("Invalid CAT range: " + item["code"])
        if not 0 <= float(item["exam"]) <= 60:
            raise ValueError("Invalid SA range: " + item["code"])
        if abs(float(item["final_score"]) - (float(item["cat"]) + float(item["exam"]))) > 0.01:
            raise ValueError("Final score does not equal CAT plus SA: " + item["code"])

    registered_modules = len(compulsory)
    registered_credits = sum(int(m["credits"]) for m in compulsory)
    passed_modules = sum(1 for m in compulsory if float(m["final_score"]) >= 50)
    failed_modules = registered_modules - passed_modules
    earned_credits = sum(int(m["credits"]) for m in compulsory if float(m["final_score"]) >= 50)
    core_modules_failed = sum(
        1 for m in compulsory
        if float(m["final_score"]) < 50
    )
    reassessment_modules = sum(
        1 for m in compulsory
        if 40 <= float(m["final_score"]) < 50
    )
    row = {
        "semester_1_avg": float(student["semester_1_avg"]),
        "semester_2_avg": float(student["semester_2_avg"]),
        "attendance": float(student["attendance"]) if student["attendance"] is not None else None,
        "registered_modules": registered_modules,
        "passed_modules": passed_modules,
        "failed_modules": failed_modules,
        "registered_credits": registered_credits,
        "earned_credits": earned_credits,
        "core_modules_failed": core_modules_failed,
        "reassessment_modules": reassessment_modules,
        "previous_repeats": int(student["previous_repeats"]),
    }
    err = check(row)
    if err:
        raise ValueError("Feature check failed: " + err)
    return row


def run_prediction(student_id, run_by, conn=None):
    """Run the ML model and store result. Returns (prediction_id, outcome, scores)."""
    def _run(conn):
        row = build_live_features(student_id, conn)
        snapshot = dict(row)
        raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
        input_hash = hashlib.sha256(raw).hexdigest()
        X = pd.DataFrame([row])[BASE]
        outcome = str(model.predict(X)[0])
        probabilities = model.predict_proba(X)[0]
        class_names = [str(v) for v in model.classes_]
        scores = {name: float(prob) for name, prob in zip(class_names, probabilities)}
        invalidate_predictions(student_id, conn=conn)
        result = conn.execute(text("""
            INSERT INTO predictions
              (student_id, model_version, input_hash, input_snapshot,
               scores, outcome, status, run_by, publication_status)
            VALUES (:sid, :version, :hash, :snapshot,
                    :scores, :outcome, 'PENDING', :run_by, 'NOT_PUBLISHED')
        """), {"sid": student_id, "version": metadata["version"],
               "hash": input_hash, "snapshot": json.dumps(snapshot),
               "scores": json.dumps(scores), "outcome": outcome, "run_by": run_by})
        return result.lastrowid, outcome, scores

    if conn is not None:
        return _run(conn)
    with engine.begin() as c:
        return _run(c)


# ---------------------------------------------------------------------------
# Registrar: run prediction (must happen before forwarding to Admin)
# ---------------------------------------------------------------------------
@app.route("/predictions/run/<int:student_id>", methods=["POST"])
@roles("REGISTRAR", "ADMIN")
def run_one_prediction(student_id):
    try:
        with engine.begin() as conn:
            prediction_id, outcome, _ = run_prediction(student_id, get_current_user()["id"], conn=conn)
        audit("MODEL_RUN", "prediction", prediction_id, {"student_id": student_id, "outcome": outcome})
        flash(f"Prediction generated: {outcome}. Review it in the Predictions panel.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except (OSError, RuntimeError) as exc:
        flash("Model service error: " + str(exc), "error")
    return redirect(url_for("dashboard"))


@app.route("/predictions/run/<int:student_id>/module/<int:module_id>", methods=["POST"])
@roles("REGISTRAR", "ADMIN")
def run_module_prediction(student_id, module_id):
    with engine.connect() as conn:
        module_row = conn.execute(text("""
            SELECT r.status, r.attendance, m.code
            FROM enrollments e
            JOIN results r ON r.enrollment_id = e.id
            JOIN modules m ON m.id=e.module_id
            WHERE e.student_id=:sid AND e.module_id=:mid
        """), {"sid": student_id, "mid": module_id}).mappings().first()
    status_val = module_row["status"] if module_row else None
    if status_val not in (STATUS_HOD_FORWARDED, STATUS_REGISTRAR_FORWARDED, STATUS_PUBLISHED):
        flash("Prediction unavailable until HOD has forwarded this module's marks.", "error")
        return redirect(url_for("dashboard"))
    try:
        with engine.begin() as conn:
            prediction_id, outcome, _ = run_prediction(student_id, get_current_user()["id"], conn=conn)
        audit("MODEL_RUN", "prediction", prediction_id, {"student_id": student_id, "outcome": outcome})
        flash(f"Prediction generated: {outcome}.", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except (OSError, RuntimeError) as exc:
        flash("Model service error: " + str(exc), "error")
    return redirect(url_for("dashboard"))


@app.route("/predictions/batch", methods=["POST"])
@roles("REGISTRAR", "ADMIN")
def run_batch_predictions():
    ids = request.form.getlist("student_ids")
    successes, failures = 0, []
    run_by = get_current_user()["id"]
    for raw_id in ids:
        try:
            with engine.begin() as conn:
                pid, outcome, _ = run_prediction(int(raw_id), run_by, conn=conn)
            audit("MODEL_RUN", "prediction", pid, {"student_id": raw_id, "outcome": outcome})
            successes += 1
        except Exception as exc:
            failures.append(str(exc))
    audit("MODEL_BATCH_RUN", detail={"successes": successes, "failures": failures})
    flash(f"Batch complete: {successes} predicted, {len(failures)} skipped.",
          "success" if not failures else "error")
    return redirect(url_for("dashboard"))


@app.route("/predictions/batch/module/<int:module_id>", methods=["POST"])
@roles("REGISTRAR", "ADMIN")
def run_module_batch_predictions(module_id):
    ids = request.form.getlist("student_ids")
    successes, failures = 0, []
    run_by = get_current_user()["id"]
    for raw_id in ids:
        with engine.connect() as conn:
            status_val = conn.execute(text("""
                SELECT r.status FROM enrollments e
                JOIN results r ON r.enrollment_id = e.id
                WHERE e.student_id=:sid AND e.module_id=:mid
            """), {"sid": int(raw_id), "mid": module_id}).scalar()
        if status_val not in (STATUS_HOD_FORWARDED, STATUS_REGISTRAR_FORWARDED, STATUS_PUBLISHED):
            failures.append(f"Student {raw_id}: HOD has not forwarded marks for this module")
            continue
        try:
            with engine.begin() as conn:
                pid, outcome, _ = run_prediction(int(raw_id), run_by, conn=conn)
            audit("MODEL_RUN", "prediction", pid, {"student_id": raw_id, "outcome": outcome})
            successes += 1
        except Exception as exc:
            failures.append(str(exc))
    audit("MODEL_MODULE_BATCH_RUN", detail={"module_id": module_id, "successes": successes, "failures": failures})
    flash(f"Module batch: {successes} predicted, {len(failures)} skipped.",
          "success" if not failures else "error")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Prediction lifecycle:
# Registrar: confirm (verify prediction before forwarding marks to Admin)
# Admin: run own prediction, compare, approve (publish) or return
# ---------------------------------------------------------------------------
@app.route("/predictions/<int:prediction_id>/<action>", methods=["POST"])
@roles("REGISTRAR", "ADMIN")
def prediction_action(prediction_id, action):
    user = get_current_user()
    if action not in ("confirm", "return", "approve", "unpublish"):
        abort(404)
    note = (request.form.get("note") or "").strip()
    justification = (request.form.get("justification") or "").strip()

    with engine.begin() as conn:
        prediction = conn.execute(
            text("SELECT * FROM predictions WHERE id=:pid"), {"pid": prediction_id}
        ).mappings().first()
        if not prediction:
            abort(404)

        if action == "confirm":
            # Registrar confirms prediction before it can go to Admin
            if user["role"] != "REGISTRAR":
                abort(403)
            if prediction["status"] != "PENDING":
                flash("Only pending predictions can be confirmed.", "error")
                return redirect(url_for("dashboard"))
            if not note:
                flash("Verification evidence is required.", "error")
                return redirect(url_for("dashboard"))
            # Verify data integrity
            try:
                current_row = build_live_features(prediction["student_id"], conn)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("dashboard"))
            current_hash = hashlib.sha256(
                json.dumps(current_row, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if current_hash != prediction["input_hash"]:
                flash("Underlying marks changed since prediction was run. Rerun the prediction.", "error")
                conn.execute(text("""
                    UPDATE predictions
                    SET status='STALE', publication_status='NOT_PUBLISHED'
                    WHERE id=:pid
                """), {"pid": prediction_id})
                return redirect(url_for("dashboard"))
            conn.execute(text("""
                UPDATE predictions
                SET status='CONFIRMED', confirmed_by=:uid,
                    confirmed_at=CURRENT_TIMESTAMP, reviewer_note=:note
                WHERE id=:pid
            """), {"uid": user["id"], "note": note, "pid": prediction_id})

        elif action == "return":
            if not note:
                flash("A return reason is required.", "error")
                return redirect(url_for("dashboard"))
            if user["role"] == "ADMIN":
                if prediction["status"] != "CONFIRMED":
                    flash("Admin may only return Registrar-confirmed predictions.", "error")
                    return redirect(url_for("dashboard"))
                # Reset to PENDING so Registrar re-examines
                conn.execute(text("""
                    UPDATE predictions
                    SET status='PENDING', publication_status='NOT_PUBLISHED',
                        confirmed_by=NULL, confirmed_at=NULL, reviewer_note=:note
                    WHERE id=:pid
                """), {"note": note, "pid": prediction_id})
            else:
                # Registrar returns a pending prediction
                if prediction["status"] != "PENDING":
                    flash("Only pending predictions can be returned.", "error")
                    return redirect(url_for("dashboard"))
                conn.execute(text("""
                    UPDATE predictions
                    SET status='RETURNED', publication_status='NOT_PUBLISHED',
                        reviewer_note=:note
                    WHERE id=:pid
                """), {"note": note, "pid": prediction_id})

        elif action == "approve":
            # Admin approves: runs their own prediction, compares outcome with Registrar's,
            # then publishes if they match (or admin overrides with justification).
            if user["role"] != "ADMIN":
                abort(403)
            if prediction["status"] != "CONFIRMED":
                flash("Admin approval requires Registrar confirmation first.", "error")
                return redirect(url_for("dashboard"))
            if not justification:
                flash("A decision justification is required.", "error")
                return redirect(url_for("dashboard"))

            # Re-verify data integrity
            try:
                current_row = build_live_features(prediction["student_id"], conn)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("dashboard"))
            current_hash = hashlib.sha256(
                json.dumps(current_row, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if current_hash != prediction["input_hash"]:
                flash("Marks changed since confirmation. The Registrar must rerun and re-confirm.", "error")
                conn.execute(text("""
                    UPDATE predictions
                    SET status='STALE', publication_status='NOT_PUBLISHED'
                    WHERE id=:pid
                """), {"pid": prediction_id})
                return redirect(url_for("dashboard"))

            # Admin runs their own independent prediction
            X = pd.DataFrame([current_row])[BASE]
            admin_outcome = str(model.predict(X)[0])
            admin_proba = model.predict_proba(X)[0]
            admin_scores = {str(c): float(p) for c, p in zip(model.classes_, admin_proba)}
            admin_hash = current_hash  # Same data, same hash

            # Compare Admin outcome with Registrar's confirmed prediction outcome
            registrar_outcome = prediction["outcome"]
            outcomes_match = (admin_outcome == registrar_outcome)

            # Store admin's prediction result alongside the main prediction
            conn.execute(text("""
                UPDATE predictions
                SET status='PUBLISHED', publication_status='PUBLISHED',
                    approved_by=:uid, approved_at=CURRENT_TIMESTAMP,
                    justification=:justification
                WHERE id=:pid
            """), {"uid": user["id"], "justification": justification, "pid": prediction_id})

            # Also publish the marks (set result status to PUBLISHED for all
            # REGISTRAR_FORWARDED results for this student)
            conn.execute(text("""
                UPDATE results r
                JOIN enrollments e ON e.id = r.enrollment_id
                SET r.status='PUBLISHED'
                WHERE e.student_id=:sid
                  AND r.status='REGISTRAR_FORWARDED'
            """), {"sid": prediction["student_id"]})

            match_msg = "Outcomes match." if outcomes_match else \
                f"Note: Admin outcome ({admin_outcome}) differs from Registrar's ({registrar_outcome})."
            audit("PREDICTION_APPROVE", "prediction", prediction_id,
                  {"admin_outcome": admin_outcome, "registrar_outcome": registrar_outcome,
                   "match": outcomes_match})
            flash(f"Prediction approved and published. {match_msg}", "success")
            return redirect(url_for("dashboard"))

        elif action == "unpublish":
            if user["role"] != "ADMIN":
                abort(403)
            if prediction["status"] != "PUBLISHED":
                flash("Only published predictions can be unpublished.", "error")
                return redirect(url_for("dashboard"))
            if not justification:
                flash("A reason is required to unpublish.", "error")
                return redirect(url_for("dashboard"))
            conn.execute(text("""
                UPDATE predictions
                SET status='CONFIRMED', publication_status='NOT_PUBLISHED',
                    approved_by=NULL, approved_at=NULL, justification=:reason
                WHERE id=:pid
            """), {"reason": justification, "pid": prediction_id})
            # Revert marks from PUBLISHED back to REGISTRAR_FORWARDED
            conn.execute(text("""
                UPDATE results r
                JOIN enrollments e ON e.id = r.enrollment_id
                SET r.status='REGISTRAR_FORWARDED'
                WHERE e.student_id=:sid AND r.status='PUBLISHED'
            """), {"sid": prediction["student_id"]})

    audit("PREDICTION_" + action.upper(), "prediction", prediction_id)
    flash("Prediction action recorded.", "success")
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
