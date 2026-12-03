"""U1 student data, authorization, and adapter safety contracts."""

import logging
import re
from copy import deepcopy
from datetime import date
from hashlib import sha256

import pytest


STUDENTS = "/api/students"
GRADES = f"{STUDENTS}/S1/grades"
TREND = f"{STUDENTS}/S1/trend"
MATH = "数学"
ENGLISH = "英語"
FAKE_COOKIE = "session=synthetic-invalid-session-0000000000000000"


def assert_denial(response, db, status, code):
    assert response.status_code == status
    assert response.json() == {"error": code}
    assert db.business_reads == [], "denial must precede reading grades or aggregates"
    assert db.writes == [], "GET must not write business or technical data"


def test_at_01_self_grades(rig):
    with rig.client() as client:
        rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(GRADES)

    assert response.status_code == 200
    assert response.json() == {
        "grades": [
            {"exam_id": "E1", "exam_date": "2026-01-10", "subject": MATH, "score": 60},
            {"exam_id": "E1", "exam_date": "2026-01-10", "subject": ENGLISH, "score": 70},
            {"exam_id": "E2", "exam_date": "2026-02-10", "subject": MATH, "score": 80},
        ]
    }
    assert any("grade" in call.relations for call in rig.db.business_reads)
    assert rig.db.writes == []


@pytest.mark.parametrize(
    "with_same_day_scores",
    [pytest.param(False, id="baseline"), pytest.param(True, id="zero-and-same-day")],
)
def test_at_02_self_trend(rig, with_same_day_scores):
    expected = [
        {"exam_id": "E1", "date": "2026-01-10", "score": 60},
        {"exam_id": "E2", "date": "2026-02-10", "score": 80},
    ]
    if with_same_day_scores:
        rig.db.tables["exam"].insert(
            0, {"exam_id": "E4", "exam_date": date(2026, 3, 10), "label": "E4"}
        )
        rig.db.tables["grade"][0:0] = [
            {"student_id": "S1", "exam_id": "E4", "subject": MATH, "score": 90},
            {"student_id": "S1", "exam_id": "E3", "subject": MATH, "score": 0},
        ]
        expected += [
            {"exam_id": "E3", "date": "2026-03-10", "score": 0},
            {"exam_id": "E4", "date": "2026-03-10", "score": 90},
        ]
    with rig.client() as client:
        rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(TREND, params={"subject": MATH})

    assert response.status_code == 200
    assert response.json() == {"points": expected}
    assert rig.db.writes == []


@pytest.mark.parametrize(
    ("student", "view"),
    [
        pytest.param("S2", "grades", id="s2-grades"),
        pytest.param("S3", "grades", id="s3-grades"),
        pytest.param("S404", "grades", id="absent-grades"),
        pytest.param("S2", "trend", id="s2-trend"),
        pytest.param("S3", "trend", id="s3-trend"),
        pytest.param("S404", "trend", id="absent-trend"),
    ],
)
def test_at_08_no_other_student_data(rig, student, view):
    params = {"subject": MATH} if view == "trend" else {}
    with rig.client() as client:
        rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(f"{STUDENTS}/{student}/{view}", params=params)

    assert_denial(response, rig.db, 403, "FORBIDDEN")


def test_at_11_student_list_only_self(rig):
    with rig.client() as client:
        rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(STUDENTS)

    assert response.status_code == 200
    assert response.json() == {"students": [{"student_id": "S1", "display_name": "S1"}]}
    assert rig.db.writes == []


@pytest.mark.parametrize(
    ("session", "path", "params"),
    [
        pytest.param(session, path, params, id=f"{session}-{view}")
        for session in ("none", "fake", "revoked", "inactive")
        for view, path, params in (
            ("students", STUDENTS, {}),
            ("grades", GRADES, {}),
            ("trend", TREND, {"subject": MATH}),
        )
    ],
)
def test_at_12_requires_current_session(rig, session, path, params):
    with rig.client() as client:
        # Only the revoked and inactive scenarios start with an issued session.
        headers = {}
        if session == "fake":
            headers = {"Cookie": FAKE_COOKIE}
        elif session == "revoked":
            rig.authenticated(client)
            (issued,) = rig.db.tables["session"]
            issued["revoked_at"] = rig.clock()
        elif session == "inactive":
            rig.authenticated(client)
            rig.account("A1")["active"] = False

        rig.db.clear_calls()
        response = client.get(path, params=params, headers=headers)

    assert_denial(response, rig.db, 401, "UNAUTHENTICATED")


@pytest.mark.parametrize(
    ("path", "params"),
    [
        pytest.param(STUDENTS, {}, id="students"),
        pytest.param(f"{STUDENTS}/S2/grades", {}, id="grades"),
        pytest.param(f"{STUDENTS}/S2/trend", {"subject": MATH}, id="trend"),
    ],
)
def test_at_12_client_cannot_choose_identity(rig, path, params):
    with rig.client() as client:
        rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(path, params={**params, "role": "OPERATOR", "account_id": "O1"})

    if path == STUDENTS:
        assert response.status_code == 200
        assert response.json() == {"students": [{"student_id": "S1", "display_name": "S1"}]}
        assert rig.db.writes == []
    else:
        assert_denial(response, rig.db, 403, "FORBIDDEN")


@pytest.mark.parametrize(
    ("session", "student", "status", "code"),
    [
        pytest.param("none", "S1", 401, "UNAUTHENTICATED", id="no-cookie"),
        pytest.param("fake", "S1", 401, "UNAUTHENTICATED", id="fake-cookie"),
        pytest.param("valid", "S2", 403, "FORBIDDEN", id="wrong-student"),
        pytest.param("valid", "S1", 422, "INVALID_INPUT", id="authorized-student"),
    ],
)
def test_at_12_authentication_and_authorization_precede_validation(
    rig, session, student, status, code
):
    with rig.client() as client:
        headers = {"Cookie": FAKE_COOKIE} if session == "fake" else {}
        if session == "valid":
            rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(
            f"{STUDENTS}/{student}/trend", params={"subject": "invalid"}, headers=headers
        )

    assert_denial(response, rig.db, status, code)


def test_at_16_rejects_invalid_subject(rig):
    with rig.client() as client:
        rig.authenticated(client)
        rig.db.clear_calls()
        response = client.get(TREND, params={"subject": "数学' OR '1'='1"})

    assert_denial(response, rig.db, 422, "INVALID_INPUT")


def test_at_16_subject_is_a_separate_sql_bind(rig):
    expected_points = {
        MATH: [
            {"exam_id": "E1", "date": "2026-01-10", "score": 60},
            {"exam_id": "E2", "date": "2026-02-10", "score": 80},
        ],
        ENGLISH: [{"exam_id": "E1", "date": "2026-01-10", "score": 70}],
    }
    statements = []
    with rig.client() as client:
        rig.authenticated(client)
        for subject, points in expected_points.items():
            rig.db.clear_calls()
            response = client.get(TREND, params={"subject": subject})
            assert response.status_code == 200
            assert response.json() == {"points": points}
            # Observe every query, not just the already-conforming subset.
            for call in rig.db.queries:
                assert MATH not in call.sql and ENGLISH not in call.sql
            queries = list(rig.db.queries)
            assert rig.db.business_reads
            for call in queries:
                placeholders = set(re.findall(r"%\(([A-Za-z_]\w*)\)s", call.sql))
                assert placeholders <= call.binds.keys()
                assert all(name in placeholders
                           for name, value in call.binds.items() if value in (MATH, ENGLISH))
            statements.append(queries)
            assert rig.db.writes == []

    math_queries, english_queries = statements
    assert [call.sql for call in math_queries] == [call.sql for call in english_queries], (
        "the subject must not change any observed SQL template"
    )
    subject_bound = False
    for math_call, english_call in zip(math_queries, english_queries, strict=True):
        assert math_call.relations == english_call.relations
        assert math_call.binds.keys() == english_call.binds.keys()
        placeholders = set(re.findall(r"%\(([A-Za-z_]\w*)\)s", math_call.sql))
        for name, math_value in math_call.binds.items():
            english_value = english_call.binds[name]
            if math_value != english_value:
                assert name in placeholders and (math_value, english_value) == (MATH, ENGLISH)
                subject_bound |= "grade" in math_call.relations
    assert subject_bound, "the grade query must receive the subject through a named bind"


def test_at_17_seed_rejects_student_role_inconsistency(rig):
    validate_seed = rig.validate_seed()
    valid = deepcopy(rig.db.tables)
    assert validate_seed(rig.db) is None
    assert rig.db.tables == valid
    assert rig.db.writes == [], "normal seed validation must not write"

    rig.account("A1")["role"] = "TEACHER"
    invalid = deepcopy(rig.db.tables)
    rig.db.clear_calls()
    with pytest.raises(ValueError):
        validate_seed(rig.db)

    assert rig.db.tables == invalid
    assert rig.db.writes == []


def test_at_17_student_role_inconsistency_denied_by_service(rig):
    with rig.client() as client:
        rig.authenticated(client)
        # A teacher would normally be eligible for trend access, so this
        # fixture change distinguishes fail-closed role consistency.
        rig.account("A1")["role"] = "TEACHER"
        for path, params in ((GRADES, {}), (TREND, {"subject": MATH})):
            rig.db.clear_calls()
            response = client.get(path, params=params)
            assert_denial(response, rig.db, 403, "FORBIDDEN")


@pytest.mark.parametrize(
    "fault",
    [pytest.param("grade", id="grade-read"), pytest.param("session", id="session-lookup")],
)
def test_at_18_dependency_failure_is_safe_and_is_not_retried(rig, fault, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    with rig.client() as client:
        token = rig.authenticated(client)
        capsys.readouterr()
        mark = len(caplog.records)
        rig.db.clear_calls()
        rig.db.fail_read = fault
        response = client.get(TREND, params={"subject": MATH})
        captured = capsys.readouterr()
        records = caplog.records[mark:]
        observed = [response.text, captured.out, captured.err,
                    *(record.getMessage() for record in records),
                    *(str(record.__dict__) for record in records)]
        protected = (rig.db.failure_detail, token, sha256(token.encode("utf-8")).hexdigest(),
                     rig.wrong_password, *rig.passwords.values(),
                     *(row["password_hash"] for row in rig.db.tables["account"]))
        assert not any(secret in output for secret in protected for output in observed), (
            "dependency failure response or logs contain a synthetic secret or exception detail"
        )

    assert response.status_code == 503
    assert response.json() == {"error": "UNAVAILABLE"}
    assert rig.db.failure_detail not in response.text
    assert token not in response.text
    assert rig.db.writes == []
    assert rig.db.fail_read is None, "the designated dependency must receive the injected fault"
    assert sum(fault in call.relations for call in rig.db.queries) == 1
    if fault == "session":
        assert rig.db.business_reads == []
