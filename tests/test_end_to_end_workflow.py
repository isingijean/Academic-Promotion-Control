import os
import re
import sys

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app


load_dotenv()
engine = create_engine(os.environ["DEPLOY_DB_URL"], pool_pre_ping=True)
app.app.config["TESTING"] = True


def login(username):
    client = app.app.test_client()
    page = client.get("/login")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
    assert match
    response = client.post(
        "/login",
        data={
            "username": username,
            "password": "ChangeMe123!",
            "csrf_token": match.group(1),
        },
        follow_redirects=False,
    )
    assert response.status_code in (302, 303)
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    refreshed = re.search(
        r'name="csrf_token" value="([^"]+)"',
        dashboard.get_data(as_text=True),
    )
    assert refreshed
    return client, refreshed.group(1)


def test_complete_demo_workflow():
    with engine.connect() as conn:
        student_id = conn.execute(text(
            "SELECT id FROM students WHERE student_id='26RP00001'"
        )).scalar_one()
        enrollment_id = conn.execute(text("""
            SELECT e.id FROM enrollments e
            JOIN modules m ON m.id=e.module_id
            WHERE e.student_id=:sid AND m.code='001'
        """), {"sid": student_id}).scalar_one()

    lecturer, csrf = login("lecturer_demo")
    draft = lecturer.post(
        f"/lecturer/results/{enrollment_id}",
        data={"cat": "30", "exam": "55", "attendance": "92", "action": "draft", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert draft.status_code in (302, 303)
    submitted = lecturer.post(
        f"/lecturer/results/{enrollment_id}",
        data={"cat": "30", "exam": "55", "attendance": "92", "action": "submit", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert submitted.status_code in (302, 303)

    with engine.connect() as conn:
        result_id = conn.execute(text(
            "SELECT r.id FROM results r WHERE r.enrollment_id=:eid"
        ), {"eid": enrollment_id}).scalar_one()

    hod, hod_csrf = login("hod_demo")
    forwarded = hod.post(
        f"/hod/results/{result_id}/forward",
        data={"csrf_token": hod_csrf},
        follow_redirects=False,
    )
    assert forwarded.status_code in (302, 303)

    registrar, registrar_csrf = login("registrar_demo")
    prediction = registrar.post(
        f"/predictions/run/{student_id}",
        data={"csrf_token": registrar_csrf},
        follow_redirects=False,
    )
    assert prediction.status_code in (302, 303)
    with engine.connect() as conn:
        prediction_id = conn.execute(text("""
            SELECT id FROM predictions
            WHERE student_id=:sid ORDER BY id DESC LIMIT 1
        """), {"sid": student_id}).scalar_one()

    confirmed = registrar.post(
        f"/predictions/{prediction_id}/confirm",
        data={"note": "Verified against official marks", "csrf_token": registrar_csrf},
        follow_redirects=False,
    )
    assert confirmed.status_code in (302, 303)

    admin, admin_csrf = login("admin_demo")
    approved = admin.post(
        f"/predictions/{prediction_id}/approve",
        data={"justification": "Approved under institutional regulations", "csrf_token": admin_csrf},
        follow_redirects=False,
    )
    assert approved.status_code in (302, 303)

    student, _ = login("student_demo")
    page = student.get("/")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Marks pending" in body or "Promotion result" in body
