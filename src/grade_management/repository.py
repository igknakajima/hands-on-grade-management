"""SQL access through the injected PostgreSQL adapter."""


def _single(db, sql, params):
    rows = db.query(sql, params)
    if len(rows) > 1:
        raise ValueError("Expected at most one row")
    return rows[0] if rows else None


def account_by_login(db, login_name):
    return _single(
        db,
        """
        SELECT account_id, password_hash, role, active
        FROM account
        WHERE login_name = %(login_name)s
        """,
        {"login_name": login_name},
    )


def throttle_state(db, login_name):
    return _single(
        db,
        """
        SELECT failure_count, blocked_until
        FROM loginthrottle
        WHERE login_name = %(login_name)s
        """,
        {"login_name": login_name},
    )


def record_failure(db, login_name, failure_count, blocked_until):
    affected = db.execute(
        """
        INSERT INTO loginthrottle (login_name, failure_count, blocked_until)
        VALUES (%(login_name)s, %(failure_count)s, %(blocked_until)s)
        ON CONFLICT (login_name) DO UPDATE
        SET failure_count = excluded.failure_count,
            blocked_until = excluded.blocked_until
        """,
        {
            "login_name": login_name,
            "failure_count": failure_count,
            "blocked_until": blocked_until,
        },
    )
    if affected != 1:
        raise RuntimeError("Login failure was not recorded")


def reset_throttle(db, login_name):
    affected = db.execute(
        """
        UPDATE loginthrottle
        SET failure_count = 0, blocked_until = NULL
        WHERE login_name = %(login_name)s
        """,
        {"login_name": login_name},
    )
    if affected != 1:
        raise RuntimeError("Login throttle was not reset")


def issue_session(db, token_hash, account_id, issued_at, expires_at):
    affected = db.execute(
        """
        INSERT INTO session (token_hash, account_id, issued_at, expires_at)
        VALUES (%(token_hash)s, %(account_id)s, %(issued_at)s, %(expires_at)s)
        """,
        {
            "token_hash": token_hash,
            "account_id": account_id,
            "issued_at": issued_at,
            "expires_at": expires_at,
        },
    )
    if affected != 1:
        raise RuntimeError("Session was not inserted")


def revoke_session(db, token_hash, revoked_at):
    db.execute(
        """
        UPDATE session
        SET revoked_at = %(revoked_at)s
        WHERE token_hash = %(token_hash)s AND revoked_at IS NULL
        """,
        {"token_hash": token_hash, "revoked_at": revoked_at},
    )


def session_account(db, token_hash, now):
    return _single(
        db,
        """
        SELECT a.account_id, a.role
        FROM session AS s
        JOIN account AS a ON a.account_id = s.account_id
        WHERE s.token_hash = %(token_hash)s
          AND s.revoked_at IS NULL
          AND s.issued_at <= %(now)s
          AND s.expires_at > %(now)s
          AND a.active IS TRUE
        """,
        {"token_hash": token_hash, "now": now},
    )


def student_for_account(db, account_id):
    return _single(
        db,
        """
        SELECT student_id, display_name
        FROM student
        WHERE account_id = %(account_id)s
        """,
        {"account_id": account_id},
    )


def grades_for_student(db, student_id):
    return db.query(
        """
        SELECT g.exam_id, e.exam_date, g.subject, g.score
        FROM grade AS g
        JOIN exam AS e ON e.exam_id = g.exam_id
        WHERE g.student_id = %(student_id)s
        ORDER BY e.exam_date, g.exam_id, g.subject
        """,
        {"student_id": student_id},
    )


def trend_for_student(db, student_id, subject):
    return db.query(
        """
        SELECT g.exam_id, e.exam_date AS date, g.score
        FROM grade AS g
        JOIN exam AS e ON e.exam_id = g.exam_id
        WHERE g.student_id = %(student_id)s AND g.subject = %(subject)s
        ORDER BY e.exam_date, g.exam_id
        """,
        {"student_id": student_id, "subject": subject},
    )
