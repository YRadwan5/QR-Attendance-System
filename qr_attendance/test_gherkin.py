
import os
import re
import time
import importlib

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import scenarios, given, when, then, parsers


scenarios("features/attendance.feature")

TEST_PASSWORD = "TestPass123!"
ADMIN_PASSWORD = "TestAdmin123!"


@pytest.fixture
def system(tmp_path, monkeypatch):
    test_db = tmp_path / "gherkin_test.db"

    monkeypatch.setenv("ATTENDANCE_DB", str(test_db))
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("HTTPS_ONLY", "0")

    module = importlib.import_module("app")

    monkeypatch.setattr(module, "DB", test_db)

    module.init()

    assert module.DB == test_db

    with (
        TestClient(module.app) as admin,
        TestClient(module.app) as teacher,
        TestClient(module.app) as student,
        TestClient(module.app) as outsider,
        TestClient(module.app) as guest,
    ):
        def login(client, email, password=TEST_PASSWORD):
            response = client.post(
                "/auth",
                data={
                    "email": email,
                    "password": password,
                },
            )

            assert response.status_code == 200
            assert "Sign out" in response.text

        def action(client, action_name, **data):
            page = client.get("/").text

            csrf = re.search(
                r'name="csrf" value="([^"]+)"',
                page,
            )

            assert csrf is not None

            return client.post(
                "/action",
                data={
                    "csrf": csrf.group(1),
                    "action": action_name,
                    **data,
                },
            )

        login(
            admin,
            "admin@example.com",
            ADMIN_PASSWORD,
        )

        response = action(
            admin,
            "create_user",
            role="instructor",
            name="Test Instructor",
            email="teacher@example.com",
            password=TEST_PASSWORD,
        )

        assert "Saved successfully" in response.text

        for client, email, student_id in [
            (student, "student@example.com", "S1"),
            (outsider, "outsider@example.com", "S2"),
        ]:
            response = client.post(
                "/auth",
                data={
                    "action": "register",
                    "name": student_id,
                    "email": email,
                    "student_id": student_id,
                    "password": TEST_PASSWORD,
                },
            )

            assert "Account created" in response.text

        login(teacher, "teacher@example.com")
        login(student, "S1")
        login(outsider, "S2")

        response = action(
            teacher,
            "course",
            name="Software Engineering",
            code="SE101",
        )

        assert "Saved successfully" in response.text

        with module.db() as connection:
            course_id = connection.execute(
                "SELECT id FROM courses WHERE code='SE101'"
            ).fetchone()[0]

        response = action(
            teacher,
            "enroll",
            course=course_id,
            student="S1",
        )

        assert "Saved successfully" in response.text

        response = action(
            teacher,
            "session",
            course=course_id,
            minutes=15,
        )

        assert "Saved successfully" in response.text

        with module.db() as connection:
            session = connection.execute(
                "SELECT id, token FROM sessions"
            ).fetchone()

        yield {
            "module": module,
            "student": student,
            "outsider": outsider,
            "guest": guest,
            "action": action,
            "session_id": session["id"],
            "token": session["token"],
        }


@given("an active attendance session")
def active_session(system):
    with system["module"].db() as connection:
        session = connection.execute(
            "SELECT active, expires FROM sessions WHERE id=?",
            (system["session_id"],),
        ).fetchone()

    assert session["active"] == 1
    assert session["expires"] > int(time.time())


@given("an expired attendance session")
def expired_session(system):
    now = int(time.time())

    with system["module"].db() as connection:
        connection.execute(
            """
            UPDATE sessions
            SET created=?, expires=?
            WHERE id=?
            """,
            (
                now - 120,
                now - 60,
                system["session_id"],
            ),
        )


@when("an enrolled student submits the valid QR code")
def valid_attendance(system):
    system["response"] = system["action"](
        system["student"],
        "checkin",
        token=system["token"],
    )


@when("an enrolled student submits the same QR code twice")
def duplicate_attendance(system):
    first = system["action"](
        system["student"],
        "checkin",
        token=system["token"],
    )

    assert "Attendance recorded successfully" in first.text

    system["response"] = system["action"](
        system["student"],
        "checkin",
        token=system["token"],
    )


@when("an unenrolled student submits the valid QR code")
def unenrolled_attendance(system):
    system["response"] = system["action"](
        system["outsider"],
        "checkin",
        token=system["token"],
    )


@when("an unauthenticated user submits the QR code")
def unauthenticated_attendance(system):
    system["response"] = system["guest"].post(
        "/action",
        data={
            "action": "checkin",
            "token": system["token"],
        },
        follow_redirects=False,
    )


@then("attendance should be recorded successfully")
def verify_success(system):
    assert (
        "Attendance recorded successfully"
        in system["response"].text
    )


@then("duplicate attendance should be rejected")
def verify_duplicate(system):
    assert "already recorded" in system["response"].text.lower()


@then("the expired session should be rejected")
def verify_expired(system):
    assert "ended or expired" in system["response"].text.lower()


@then("the unenrolled student should be rejected")
def verify_unenrolled(system):
    assert "not enrolled" in system["response"].text.lower()


@then("the user should be redirected to login")
def verify_unauthenticated(system):
    assert system["response"].status_code == 303
    assert system["response"].headers["location"] == "/"


@then(
    parsers.parse(
        "exactly {count:d} attendance record should exist"
    )
)
@then(
    parsers.parse(
        "exactly {count:d} attendance records should exist"
    )
)
def verify_record_count(system, count):
    with system["module"].db() as connection:
        actual = connection.execute(
            "SELECT COUNT(*) FROM attendance"
        ).fetchone()[0]

    assert actual == count
