"""Reuse the fixed U1 account, clock, seed, and login fixtures for U2."""

import json
import sys
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


def load_u1_fixtures():
    directory = Path(__file__).resolve().parents[1] / "u1"
    spec = spec_from_file_location("_u2_fixed_u1_fixtures", directory / "conftest.py")
    module = module_from_spec(spec)
    # The fixed U1 conftest imports its DB helper as a sibling module.
    sys.path.insert(0, str(directory))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


u1 = load_u1_fixtures()
from u2_db_fixture import U2DB

credentials = u1.credentials


@dataclass(frozen=True)
class Read:
    status: int
    body: object
    text: str
    queries: tuple
    business_reads: tuple
    writes: tuple
    unchanged: bool

    def matches(self, status, body):
        return (self.status, self.body) == (status, body) and self.read_only

    @property
    def read_only(self):
        return not self.writes and self.unchanged

    def denies(self, status, code):
        return self.matches(status, {"error": code}) and not self.business_reads


class RoleRig(u1.Rig):
    def __init__(self, credentials):
        super().__init__(credentials)
        self.db = U2DB(self.db.tables)

    def app(self):
        from grade_management.app import create_app

        return create_app(db=self.db, clock=self.clock, origin=self.origin)

    @contextmanager
    def client(self):
        from fastapi.testclient import TestClient

        with TestClient(self.app(), base_url=self.origin) as client:
            yield client

    def authenticate(self, client, account):
        response = self.login(client, account)
        assert response.status_code == 200, "fixture login must succeed"
        token = client.cookies["session"]
        assert token, "fixture login must issue a session"
        return token

    def read(self, client, path, *, params=None, headers=None):
        snapshot = deepcopy(self.db.tables)
        self.db.clear_calls()
        self.db.fixture_errors.clear()
        response = client.get(path, params=params, headers=headers)
        assert not self.db.fixture_errors, "unexpected synthetic DB adapter error"
        body = None
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type == "application/json":
            try:
                body = response.json()
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass  # The product assertion below observes the missing JSON body.
        return Read(
            response.status_code,
            body,
            response.text,
            tuple(self.db.queries),
            tuple(self.db.business_reads),
            tuple(self.db.writes),
            self.db.tables == snapshot,
        )


@pytest.fixture
def role_rig(credentials):
    return RoleRig(credentials)
