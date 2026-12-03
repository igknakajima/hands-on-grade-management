"""Synthetic fixtures for U1's in-process service tests."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from importlib import import_module
from secrets import token_urlsafe

import pytest

from u1_db_fixture import SyntheticDB


ORIGIN = "https://app.example.test"
START_TIME = datetime(2026, 4, 1, tzinfo=timezone.utc)


def product_module(name):
    try:
        return import_module(name)
    except ModuleNotFoundError as error:
        if error.name not in {"grade_management", name}:
            raise
        raise AssertionError(f"U1_PRODUCT_MODULE_ABSENT: {name}") from None


class FixedClock:
    def __init__(self):
        self.now = START_TIME

    def __call__(self):
        return self.now

    def advance(self, delta: timedelta):
        self.now += delta


@pytest.fixture(scope="session")
def credentials():
    from argon2 import PasswordHasher, Type

    hasher = PasswordHasher(
        time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16,
        encoding="utf-8", type=Type.ID,
    )
    accounts = {
        "A1": "STUDENT", "A2": "STUDENT", "A3": "STUDENT", "P1": "PARENT",
        "T1": "TEACHER", "O1": "OPERATOR", "I1": "PARENT",
    }
    passwords = {account: token_urlsafe(24) for account in accounts}
    records = [
        {
            "account_id": account, "login_name": account, "role": role,
            "active": account != "I1", "password_hash": hasher.hash(passwords[account]),
        }
        for account, role in accounts.items()
    ]
    return passwords, records


def seed_tables(accounts):
    grades = [
        ("S2", "E2", "数学", 50), ("S1", "E2", "数学", 80), ("S1", "E1", "英語", 70),
        ("S2", "E1", "数学", 40), ("S1", "E1", "数学", 60),
    ]
    applications = [
        ("S1", "K1", 2026, "PASS"), ("S2", "K1", 2026, "FAIL"),
        ("S3", "K1", 2026, "PENDING"), ("S1", "K2", 2026, "FAIL"),
        ("S3", "K3", 2026, "PENDING"), ("S1", "K1", 2025, "PASS"),
    ]
    return {
        "account": accounts,
        "student": [
            {"student_id": f"S{n}", "display_name": f"S{n}", "account_id": f"A{n}"}
            for n in (3, 1, 2)
        ],
        "guardianlink": [
            {"parent_account_id": "P1", "student_id": student} for student in ("S1", "S3")
        ],
        "exam": [
            {"exam_id": f"E{n}", "exam_date": date(2026, n, 10), "label": f"E{n}"}
            for n in (2, 3, 1)
        ],
        "grade": [
            {"student_id": student, "exam_id": exam, "subject": subject, "score": score}
            for student, exam, subject, score in grades
        ],
        "school": [{"school_id": school, "display_name": school} for school in ("K1", "K2", "K3")],
        "application": [
            {"student_id": student, "school_id": school, "exam_year": year, "result": result}
            for student, school, year, result in applications
        ],
        "session": [],
        "loginthrottle": [],
    }


class Rig:
    origin = ORIGIN

    def __init__(self, credentials):
        passwords, accounts = credentials
        self.passwords = passwords
        self.wrong_password = token_urlsafe(24)
        self.clock = FixedClock()
        self.db = SyntheticDB(seed_tables(accounts))

    def account(self, account_id):
        return next(row for row in self.db.tables["account"] if row["account_id"] == account_id)

    def app(self):
        create_app = product_module("grade_management.app").create_app
        return create_app(db=self.db, clock=self.clock, origin=self.origin)

    def validate_seed(self):
        return product_module("grade_management.seed").validate_seed

    @contextmanager
    def client(self):
        from fastapi.testclient import TestClient

        with TestClient(self.app(), base_url=self.origin, raise_server_exceptions=False) as client:
            yield client

    def login(self, client, account="A1", *, password=None):
        if password is None:
            password = self.passwords[account]
        return client.post(
            "/api/login", json={"login_name": account, "password": password},
            headers={"Origin": self.origin},
        )

    def authenticated(self, client):
        response = self.login(client)
        assert response.status_code == 200, "fixture login must succeed"
        return client.cookies["session"]


@pytest.fixture
def rig(credentials):
    return Rig(credentials)
