import os
import re
import sys

from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app


app.app.config["TESTING"] = True


def login(client, username):
    login_page = client.get("/login")
    match = re.search(
        r'name="csrf_token" value="([^"]+)"',
        login_page.get_data(as_text=True),
    )
    assert match
    return client.post(
        "/login",
        data={
            "username": username,
            "password": "ChangeMe123!",
            "csrf_token": match.group(1),
        },
        follow_redirects=False,
    )


def test_all_role_login_and_dashboards_render():
    for username in (
        "admin_demo",
        "registrar_demo",
        "hod_demo",
        "lecturer_demo",
        "student_demo",
    ):
        client = app.app.test_client()
        response = login(client, username)
        assert response.status_code in (302, 303)
        dashboard = client.get("/")
        assert dashboard.status_code == 200
        assert "dashboard" in dashboard.get_data(as_text=True).lower()


def test_cross_role_actions_are_forbidden():
    client = app.app.test_client()
    login_page = client.get("/login")
    match = re.search(
        r'name="csrf_token" value="([^"]+)"',
        login_page.get_data(as_text=True),
    )
    response = client.post(
        "/login",
        data={
            "username": "lecturer_demo",
            "password": "ChangeMe123!",
            "csrf_token": match.group(1),
        },
        follow_redirects=False,
    )
    assert response.status_code in (302, 303)
    dashboard = client.get("/")
    refreshed = re.search(
        r'name="csrf_token" value="([^"]+)"',
        dashboard.get_data(as_text=True),
    )
    forbidden = client.post(
        "/hod/modules",
        data={
            "code": "BAD",
            "title": "Unauthorized module",
            "credits": "10",
            "level": "2",
            "academic_year": "2025/2026",
            "lecturer_id": "4",
            "csrf_token": refreshed.group(1),
        },
        follow_redirects=False,
    )
    assert forbidden.status_code == 403


def test_role_specific_operational_sections_render():
    for username, required_text in (
        ("registrar_demo", "Module registration roster"),
        ("admin_demo", "Mark change history"),
        ("hod_demo", "Manage departmental modules"),
        ("lecturer_demo", "Assigned module marks"),
        ("student_demo", "My Marks"),
    ):
        client = app.app.test_client()
        login_page = client.get("/login")
        match = re.search(
            r'name="csrf_token" value="([^"]+)"',
            login_page.get_data(as_text=True),
        )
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
        assert required_text in dashboard.get_data(as_text=True)


def test_attendance_field_is_present_on_role_dashboards():
    client = app.app.test_client()
    login_page = client.get("/login")
    match = re.search(
        r'name="csrf_token" value="([^"]+)"',
        login_page.get_data(as_text=True),
    )
    client.post(
        "/login",
        data={
            "username": "lecturer_demo",
            "password": "ChangeMe123!",
            "csrf_token": match.group(1),
        },
        follow_redirects=False,
    )
    dashboard = client.get("/")
    body = dashboard.get_data(as_text=True)
    assert "Attendance" in body
    assert 'name="attendance"' in body
    assert 'id="notification-button"' in body
    assert 'id="notification-menu"' in body


def test_missing_module_attendance_is_not_a_prediction_block():
    source = open("app.py", "r", encoding="utf-8").read()
    assert "Missing attendance:" not in source


def test_admin_publish_button_is_not_blocked_by_registrar_confirmation():
    client = app.app.test_client()
    login_page = client.get("/login")
    match = re.search(
        r'name="csrf_token" value="([^"]+)"',
        login_page.get_data(as_text=True),
    )
    client.post(
        "/login",
        data={"username": "admin_demo", "password": "ChangeMe123!", "csrf_token": match.group(1)},
        follow_redirects=False,
    )
    dashboard = client.get("/")
    body = dashboard.get_data(as_text=True)
    assert "Publication does not" in body
    assert "Registrar must confirm" not in body


def test_prediction_scores_are_percentage_entries_with_selected_outcome():
    prediction = app.prepare_prediction({
        "outcome": "PROMOTED",
        "scores": '{"PROMOTED": 0.902, "REPEAT": 0.017, "REVIEW": 0.081}',
    })

    assert prediction["outcome_class"] == "promoted"
    assert prediction["score_entries"] == [
        {"label": "PROMOTED", "percentage": 90.2, "selected": True},
        {"label": "REPEAT", "percentage": 1.7, "selected": False},
        {"label": "REVIEW", "percentage": 8.1, "selected": False},
    ]
