"""U1 authentication, session, throttle, and Origin contracts."""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import wraps
from hashlib import sha256
from http.cookies import SimpleCookie
from threading import Barrier, local

import pytest


LOGIN = "/api/login"
LOGOUT = "/api/logout"
STUDENTS = "/api/students"
UNKNOWN = "SYNTHETIC_UNKNOWN"
INVALID_AUTH = {"error": "UNAUTHENTICATED"}
LIMITED = {"error": "RATE_LIMITED"}
SESSION_DURATION = timedelta(hours=8)
BLOCK_DURATION = timedelta(minutes=15)
JUST_BEFORE = timedelta(microseconds=1)


@pytest.fixture
def verifications(rig, monkeypatch):
    from argon2 import PasswordHasher, extract_parameters, low_level

    known = {
        row["password_hash"]: row["login_name"] for row in rig.db.tables["account"]
    }
    calls = []

    def record(encoded_hash):
        if isinstance(encoded_hash, bytes):
            encoded_hash = encoded_hash.decode("ascii")
        parameters = extract_parameters(encoded_hash)
        calls.append((
            known.get(encoded_hash), parameters.type.name, parameters.time_cost,
            parameters.memory_cost, parameters.parallelism,
            parameters.hash_len, parameters.salt_len,
        ))

    high_level_verify = PasswordHasher.verify
    low_level_verify = low_level.verify_secret
    observing = local()

    @wraps(high_level_verify)
    def observe_password_hasher(self, hash, password):
        record(hash)
        observing.high_level = True
        try:
            return high_level_verify(self, hash, password)
        finally:
            observing.high_level = False

    @wraps(low_level_verify)
    def observe_low_level(hash, secret, type):
        if not getattr(observing, "high_level", False):
            record(hash)
        return low_level_verify(hash, secret, type)

    monkeypatch.setattr(PasswordHasher, "verify", observe_password_hasher)
    monkeypatch.setattr(low_level, "verify_secret", observe_low_level)
    return calls


def assert_failure(response, status=401):
    assert response.status_code == status
    assert response.json() == (INVALID_AUTH if status == 401 else LIMITED)


def cookie_headers(response):
    found = []
    for header in response.headers.get_list("set-cookie"):
        parsed = SimpleCookie(header)
        if "session" in parsed:
            found.append(parsed["session"])
    return found


def secure_session_cookie(response):
    cookies = cookie_headers(response)
    assert len(cookies) == 1
    cookie = cookies[0]
    assert cookie.value
    assert cookie["secure"] and cookie["httponly"]
    assert cookie["samesite"].lower() == "lax"
    assert cookie["path"] == "/"
    assert cookie["domain"] == ""
    assert cookie["max-age"] == "28800"
    return cookie.value


def stored_session(db, token):
    digest = sha256(token.encode("utf-8"))
    matches = [
        row for row in db.tables["session"]
        if row["token_hash"] in (digest.digest(), digest.hexdigest(), digest.hexdigest().upper())
    ]
    assert len(matches) == 1, "the session must be represented by its SHA-256 digest"
    return matches[0]


def audit_values(value):
    """Flatten event values without relying on application field names."""
    if isinstance(value, dict):
        for item in value.values():
            yield from audit_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from audit_values(item)
    else:
        yield str(value)


def audit_event_matches(message, extra, *, method, path, status, when):
    # JSON, structured record attributes and unlabelled text are observations,
    # not an application serialization contract. Keep one event per record/line.
    try:
        decoded = json.loads(message)
    except (ValueError, TypeError):
        decoded = message
    values = [*audit_values(decoded), *audit_values(extra)]
    stamp_pattern = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?|(?<![\w.])\d{10}(?:\.\d+)?(?![\w.])"
    observed = []
    for value in values:
        for match in re.finditer(stamp_pattern, value):
            stamp = match.group()
            try:
                if re.fullmatch(r"\d+(?:\.\d+)?", stamp):
                    instant = datetime.fromtimestamp(float(stamp), tz=timezone.utc)
                else:
                    instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                observed.append(instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc))
            except (ValueError, TypeError, OverflowError, OSError):
                continue
    # Remove timestamp tokens before matching operation and result semantics.
    text = " ".join(re.sub(stamp_pattern, " ", value) for value in values).lower()
    words = set(re.findall(r"[a-z0-9_]+", text))
    aliases = {"login", "authenticate", "authentication"} if path == LOGIN else {
        "students", "list_students", "get_students"
    }
    paths = set(re.findall(r"/api/[a-z0-9_/-]+", text))
    methods = words & {"get", "post", "put", "patch", "delete"}
    operation_ok = (path in paths or bool(words & aliases))
    if paths and paths != {path} or methods and methods != {method.lower()}:
        return False
    positive = {"success", "successful", "ok", "allowed", "succeeded"}
    negative = {"failure", "failed", "denied", "unauthenticated", "rejected", "unauthorized"}
    codes = {word for word in words if re.fullmatch(r"[1-5]\d{2}", word)}
    expected_words, opposite = (positive, negative) if status == 200 else (negative, positive)
    # An outcome word is not affirmative evidence when the event negates or
    # qualifies it. Unclear observations are not accepted as successful audit
    # evidence; this is not a required application serialization format.
    negated = bool(words & {"not", "no", "never", "without", "cannot", "neither", "nor"}
                   or re.search(r"\b\w+n['\u2019]t\b", text))
    uncertain = bool(words & {"maybe", "possibly", "perhaps", "pending", "expected",
                              "hypothetical", "would", "if", "unconfirmed", "uncertain"}
                     or "?" in text)
    # Neither a negated success nor a negated failure proves an outcome.
    if uncertain or negated:
        return False
    result_ok = (codes == {str(status)} if codes else bool(words & expected_words))
    return (operation_ok and result_ok and not words & opposite
            and when in observed)


def assert_audit(caplog, start, captured, *, method, path, status, when):
    transport_names = ("httpx", "httpcore", "starlette", "uvicorn", "asyncio", "anyio")
    standard = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}
    events = [(record.getMessage(), {key: value for key, value in record.__dict__.items()
                                     if key not in standard})
              for record in caplog.records[start:]
              if record.name.partition(".")[0] not in transport_names]
    events.extend((line, {}) for stream in (captured.out, captured.err)
                  for line in stream.splitlines())
    assert any(audit_event_matches(message, extra, method=method, path=path,
                                   status=status, when=when) for message, extra in events), (
        "authentication outcome must have an application audit event with operation, result and time"
    )


def assert_no_credentials(response, caplog, captured, *synthetic_secrets):
    structured_log = [str(record.__dict__) for record in caplog.records]
    output = [response.text, caplog.text, captured.out, captured.err, *structured_log]
    exposed = any(secret in message for secret in synthetic_secrets for message in output)
    assert not exposed, "response or logs contain a synthetic credential"


def test_at_13_valid_password_cookie_digest_and_audit(rig, verifications, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    with rig.client() as client:
        capsys.readouterr()
        mark = len(caplog.records)
        response = rig.login(client)
        assert response.status_code == 200
        assert response.json() == {"role": "STUDENT"}
        token = secure_session_cookie(response)
        assert client.cookies["session"] == token
        assert verifications == [("A1", "ID", 3, 65536, 4, 32, 16)]
        session = stored_session(rig.db, token)
        assert session["account_id"] == "A1"
        assert session["issued_at"] == rig.clock()
        assert session["expires_at"] == rig.clock() + SESSION_DURATION
        assert session.get("revoked_at") is None
        captured = capsys.readouterr()
        assert_audit(caplog, mark, captured, method="POST", path=LOGIN, status=200, when=rig.clock())
        secrets = (rig.passwords["A1"], rig.account("A1")["password_hash"], token)
        assert not any(credential in repr(rig.db.tables["session"]) for credential in secrets)
        protected = (*secrets, sha256(token.encode("utf-8")).hexdigest())
        assert_no_credentials(response, caplog, captured, *protected)

        for headers, expected in (({"Cookie": f"session={token}"}, 200), ({}, 401)):
            client.cookies.clear()
            mark = len(caplog.records)
            response = client.get(STUDENTS, headers=headers)
            assert response.status_code == expected
            if expected == 401:
                assert response.json() == INVALID_AUTH
            captured = capsys.readouterr()
            assert_audit(caplog, mark, captured, method="GET", path=STUDENTS, status=expected, when=rig.clock())
            assert_no_credentials(response, caplog, captured, *protected)


@pytest.mark.parametrize(
    ("login_name", "valid_password"),
    [
        pytest.param("A1", False, id="wrong-password"),
        pytest.param(UNKNOWN, False, id="unknown-login"),
        pytest.param("I1", True, id="inactive-account"),
    ],
)
def test_at_13_login_failures_are_generic(
    rig, verifications, caplog, capsys, login_name, valid_password
):
    password = rig.passwords[login_name] if valid_password else rig.wrong_password
    caplog.set_level(logging.DEBUG)
    with rig.client() as client:
        capsys.readouterr()
        mark = len(caplog.records)
        response = rig.login(client, login_name, password=password)

    assert_failure(response)
    assert cookie_headers(response) == []
    assert rig.db.tables["session"] == []
    if login_name in {"A1", UNKNOWN}:
        expected_login = "A1" if login_name == "A1" else None
        assert verifications == [(expected_login, "ID", 3, 65536, 4, 32, 16)]
    captured = capsys.readouterr()
    assert_audit(caplog, mark, captured, method="POST", path=LOGIN, status=401, when=rig.clock())
    hashes = tuple(row["password_hash"] for row in rig.db.tables["account"])
    assert_no_credentials(response, caplog, captured, password, *hashes)


def test_at_13_relogin_issues_a_new_token_and_revokes_the_old_one(
    rig, caplog, capsys
):
    caplog.set_level(logging.DEBUG)
    with rig.client() as client:
        capsys.readouterr()
        mark = len(caplog.records)
        first = rig.login(client)
        assert first.status_code == 200
        old = secure_session_cookie(first)
        captured = capsys.readouterr()
        assert_audit(caplog, mark, captured, method="POST", path=LOGIN, status=200, when=rig.clock())
        assert_no_credentials(first, caplog, captured, old, rig.passwords["A1"],
                              rig.account("A1")["password_hash"], sha256(old.encode("utf-8")).hexdigest())
        mark = len(caplog.records)
        second = rig.login(client)
        assert second.status_code == 200
        new = secure_session_cookie(second)
        assert new != old
        assert client.cookies["session"] == new
        assert stored_session(rig.db, new)["account_id"] == "A1"
        assert not any(secret in repr(rig.db.tables["session"]) for secret in (old, new))
        captured = capsys.readouterr()
        assert_audit(caplog, mark, captured, method="POST", path=LOGIN, status=200, when=rig.clock())
        protected = (old, new, rig.passwords["A1"], rig.account("A1")["password_hash"],
                     sha256(old.encode("utf-8")).hexdigest(), sha256(new.encode("utf-8")).hexdigest())
        assert_no_credentials(second, caplog, captured, *protected)

        client.cookies.clear()
        mark = len(caplog.records)
        old_response = client.get(STUDENTS, headers={"Cookie": f"session={old}"})
        assert_failure(old_response)
        captured = capsys.readouterr()
        assert_audit(caplog, mark, captured, method="GET", path=STUDENTS, status=401, when=rig.clock())
        assert_no_credentials(old_response, caplog, captured, *protected)
        mark = len(caplog.records)
        new_response = client.get(STUDENTS, headers={"Cookie": f"session={new}"})
        assert new_response.status_code == 200
        assert new_response.json() == {"students": [{"student_id": "S1", "display_name": "S1"}]}
        captured = capsys.readouterr()
        assert_audit(caplog, mark, captured, method="GET", path=STUDENTS, status=200, when=rig.clock())
        assert_no_credentials(new_response, caplog, captured, *protected)


@pytest.mark.parametrize(
    ("elapsed", "is_valid"),
    [
        pytest.param(SESSION_DURATION - JUST_BEFORE, True, id="just-before"),
        pytest.param(SESSION_DURATION, False, id="at-expiry"),
        pytest.param(SESSION_DURATION + JUST_BEFORE, False, id="after-expiry"),
    ],
)
def test_at_14_expiration_is_absolute(rig, elapsed, is_valid):
    with rig.client() as client:
        token = rig.authenticated(client)
        expires = rig.clock() + SESSION_DURATION
        assert stored_session(rig.db, token)["expires_at"] == expires
        rig.clock.advance(elapsed)
        rig.db.clear_calls()
        client.cookies.clear()
        response = client.get(STUDENTS, headers={"Cookie": f"session={token}"})

    if is_valid:
        assert response.status_code == 200
        assert response.json() == {"students": [{"student_id": "S1", "display_name": "S1"}]}
        assert stored_session(rig.db, token)["expires_at"] == expires
    else:
        assert_failure(response)
    assert rig.db.writes == []


def test_at_14_logout_clears_cookie_and_revokes_session(rig):
    with rig.client() as client:
        token = rig.authenticated(client)
        response = client.post(LOGOUT, headers={"Origin": rig.origin})
        assert response.status_code == 204
        assert response.content == b""
        assert cookie_headers(response), "logout must send a session-cookie deletion"
        assert "session" not in client.cookies
        replay = client.get(STUDENTS, headers={"Cookie": f"session={token}"})

    assert_failure(replay)


def throttle_state(db, login_name):
    rows = [row for row in db.tables["loginthrottle"] if row["login_name"] == login_name]
    assert len(rows) <= 1
    return (rows[0]["failure_count"], rows[0].get("blocked_until")) if rows else (0, None)


@pytest.mark.parametrize(
    "login_name", [pytest.param("A1", id="known"), pytest.param(UNKNOWN, id="unknown")]
)
def test_at_15_five_failures_and_fifteen_minute_boundary(rig, verifications, login_name):
    with rig.client() as client:
        first_failure = rig.clock()
        for attempt in range(5):
            if attempt:
                rig.clock.advance(timedelta(seconds=1))
            assert_failure(rig.login(client, login_name, password=rig.wrong_password))
        block_end = rig.clock() + BLOCK_DURATION
        assert block_end > first_failure + BLOCK_DURATION
        assert throttle_state(rig.db, login_name) == (5, block_end)
        assert len(verifications) == 5

        password = rig.passwords.get(login_name, rig.wrong_password)
        assert_failure(rig.login(client, login_name, password=password), 429)
        rig.clock.advance(first_failure + BLOCK_DURATION - rig.clock())
        assert_failure(rig.login(client, login_name, password=password), 429)
        assert len(verifications) == 5
        assert throttle_state(rig.db, login_name) == (5, block_end)
        rig.clock.advance(block_end - rig.clock() - JUST_BEFORE)
        assert_failure(rig.login(client, login_name, password=password), 429)
        assert len(verifications) == 5
        assert throttle_state(rig.db, login_name) == (5, block_end)

        rig.clock.advance(JUST_BEFORE)
        response = rig.login(client, login_name, password=password)
        if login_name == "A1":
            assert response.status_code == 200
            assert response.json() == {"role": "STUDENT"}
            assert throttle_state(rig.db, login_name) == (0, None)
        else:
            assert_failure(response)
            assert throttle_state(rig.db, login_name) == (1, None)
        assert len(verifications) == 6


def test_at_15_success_resets_prior_failures(rig):
    with rig.client() as client:
        for _ in range(2):
            assert_failure(rig.login(client, password=rig.wrong_password))
        assert throttle_state(rig.db, "A1") == (2, None)
        assert rig.login(client).status_code == 200
        assert throttle_state(rig.db, "A1") == (0, None)
        assert_failure(rig.login(client, password=rig.wrong_password))

    assert throttle_state(rig.db, "A1") == (1, None)


@pytest.mark.parametrize(
    "login_name", [pytest.param("A1", id="known"), pytest.param(UNKNOWN, id="unknown")]
)
def test_at_15_simultaneous_failures_serialize_per_login(rig, verifications, login_name):
    from fastapi.testclient import TestClient

    app = rig.app()
    workers = 8
    gate = Barrier(workers)

    def attempt():
        client = TestClient(app, base_url=rig.origin, raise_server_exceptions=False)
        try:
            gate.wait(timeout=10)
            return rig.login(client, login_name, password=rig.wrong_password)
        finally:
            client.close()

    with TestClient(app, base_url=rig.origin, raise_server_exceptions=False):
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = [pool.submit(attempt) for _ in range(workers)]
            responses = [job.result(timeout=30) for job in jobs]

    assert sorted(response.status_code for response in responses) == [401] * 5 + [429] * 3
    for response in responses:
        assert_failure(response, status=response.status_code)
    assert len(verifications) == 5
    assert throttle_state(rig.db, login_name) == (5, rig.clock() + BLOCK_DURATION)
    throttle_writes = [call for call in rig.db.writes if "loginthrottle" in call.relations]
    assert throttle_writes
    assert all(call.login_name == login_name for call in throttle_writes)
    throttle_reads = [call for call in rig.db.queries if "loginthrottle" in call.relations]
    assert throttle_reads
    assert all(call.login_name == login_name and call.transaction_id is not None
               for call in [*throttle_reads, *throttle_writes])
    # Use the observed target row/selection, not only the transaction label.
    # No requirement on the number of transactions or SQL spelling.
    failure_updates = []
    for write in throttle_writes:
        for target, before, after in write.throttle_changes:
            assert target == login_name, "throttle update must target the requested login"
            prior_count = 0 if before is None else before["failure_count"]
            next_count = 0 if after is None else after["failure_count"]
            if next_count > prior_count:
                failure_updates.append(write)
            # A zero-state initialization is not a failure decision/update.
            if before is None and after is not None and next_count == 0 and after.get("blocked_until") is None:
                continue
            # Combine only observations of this target in this transaction
            # since its last state change. Both fields must have been read;
            # each observed value must match the state immediately before write.
            previous_change = max((earlier.sequence for earlier in throttle_writes
                                   if earlier.sequence < write.sequence
                                   and any(key == target for key, _, _ in earlier.throttle_changes)),
                                  default=0)
            observed_fields = set()
            for read in throttle_reads:
                if (read.transaction_id != write.transaction_id
                        or not previous_change < read.sequence < write.sequence
                        or read.throttle_targets != (target,)):
                    continue
                for key, fields, values in read.throttle_decisions:
                    if key != target:
                        continue
                    if before is None:
                        if values is None:
                            observed_fields.update(fields)
                    elif values is not None and all(before[field] == value
                                                     for field, value in zip(fields, values, strict=True)):
                        observed_fields.update(fields)
            assert observed_fields == {"failure_count", "blocked_until"}, (
                "state change must follow reads of the same login and prior throttle state in the same transaction"
            )
    assert failure_updates, "the observed failure updates must change the requested throttle state"
    assert rig.db.tables["session"] == []


@pytest.mark.parametrize(
    ("path", "include_origin"),
    [
        pytest.param(LOGIN, True, id="login-wrong-origin"),
        pytest.param(LOGIN, False, id="login-missing-origin"),
        pytest.param(LOGOUT, True, id="logout-wrong-origin"),
        pytest.param(LOGOUT, False, id="logout-missing-origin"),
    ],
)
def test_at_19_rejects_origin_without_session_changes(rig, verifications, path, include_origin):
    with rig.client() as client:
        token = rig.authenticated(client)
        before = deepcopy(rig.db.tables["session"])
        rig.db.clear_calls()
        verifications.clear()
        headers = {"Origin": "https://other.example.test"} if include_origin else {}
        body = {"login_name": "A1", "password": rig.passwords["A1"]} if path == LOGIN else None
        response = client.post(path, headers=headers, json=body)

    assert response.status_code == 403
    assert response.json() == {"error": "FORBIDDEN"}
    assert cookie_headers(response) == []
    assert rig.db.tables["session"] == before
    assert token not in response.text
    assert verifications == []
    assert rig.db.queries == []
    assert rig.db.writes == []
