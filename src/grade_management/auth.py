"""Password verification, throttling, and revocable sessions."""

import re
from datetime import timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from . import repository


SESSION_DURATION = timedelta(hours=8)
_SESSION_TOKEN_BYTES = 32
_SESSION_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_FAILURE_LIMIT = 5
_BLOCK_DURATION = timedelta(minutes=15)
_ROLES = frozenset({"STUDENT", "PARENT", "TEACHER", "OPERATOR"})


class AuthenticationError(Exception):
    def __init__(self, status_code):
        super().__init__(status_code)
        self.status_code = status_code


def utc_now(clock):
    now = clock()
    if now.utcoffset() != timedelta(0):
        raise ValueError("Expected a timezone-aware UTC clock")
    return now.astimezone(timezone.utc)


def _session_digest(token):
    if token and _SESSION_TOKEN.fullmatch(token):
        return sha256(token.encode("ascii")).digest()
    return None


class Authentication:
    def __init__(self, db, clock):
        self._db = db
        self._clock = clock
        self._hasher = PasswordHasher(
            time_cost=3,
            memory_cost=65536,
            parallelism=4,
            hash_len=32,
            salt_len=16,
            encoding="utf-8",
            type=Type.ID,
        )
        self._dummy_hash = self._hasher.hash(token_urlsafe(_SESSION_TOKEN_BYTES))

    def _matches_password(self, password_hash, password):
        supported = False
        if isinstance(password_hash, str):
            try:
                supported = not self._hasher.check_needs_rehash(password_hash)
            except InvalidHashError:
                pass

        candidate = password_hash if supported else self._dummy_hash
        try:
            verified = self._hasher.verify(candidate, password)
        except VerifyMismatchError:
            return False
        return supported and verified

    def login(self, login_name, password, previous_token):
        with self._db.transaction(login_name=login_name) as db:
            state = repository.throttle_state(db, login_name)
            now = utc_now(self._clock)
            blocked_until = state["blocked_until"] if state is not None else None
            if blocked_until is not None and now < blocked_until:
                raise AuthenticationError(429)

            account = repository.account_by_login(db, login_name)
            eligible = (
                account is not None
                and account["active"] is True
                and account["role"] in _ROLES
            )
            password_hash = account["password_hash"] if eligible else None
            valid_password = self._matches_password(password_hash, password)
            attempt_at = utc_now(self._clock)
            if valid_password and eligible:
                token = token_urlsafe(_SESSION_TOKEN_BYTES)
                previous_digest = _session_digest(previous_token)
                if previous_digest is not None:
                    repository.revoke_session(db, previous_digest, attempt_at)
                repository.issue_session(
                    db,
                    _session_digest(token),
                    account["account_id"],
                    attempt_at,
                    attempt_at + SESSION_DURATION,
                )
                if state is not None:
                    repository.reset_throttle(db, login_name)
                return token, account["role"]

            # Reaching a block's end resets the failure count for this attempt.
            prior_failures = (
                state["failure_count"]
                if state is not None and blocked_until is None
                else 0
            )
            failures = prior_failures + 1
            block_end = attempt_at + _BLOCK_DURATION if failures == _FAILURE_LIMIT else None
            repository.record_failure(db, login_name, failures, block_end)

        # Commit the recorded failure before returning the authentication denial.
        raise AuthenticationError(401)

    def current_account(self, token):
        digest = _session_digest(token)
        if digest is None:
            raise AuthenticationError(401)
        account = repository.session_account(self._db, digest, utc_now(self._clock))
        if account is None or account["role"] not in _ROLES:
            raise AuthenticationError(401)
        return account

    def logout(self, token):
        digest = _session_digest(token)
        if digest is not None:
            with self._db.transaction() as db:
                repository.revoke_session(db, digest, utc_now(self._clock))
