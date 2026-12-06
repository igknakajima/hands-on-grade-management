"""Extend the fixed U1 recorder with synthetic analytics SELECT support."""

import re
import sqlite3
from contextlib import closing

from u1_db_fixture import BIND, SOURCE, SyntheticDB, relation


_ANALYTICS_TABLES = {
    "school": ("school_id", "display_name"),
    "application": ("student_id", "school_id", "exam_year", "result"),
    "student": ("student_id", "display_name", "account_id"),
    "account": ("account_id", "login_name", "password_hash", "role", "active"),
}
_INTEGER_COLUMNS = {"exam_year", "active"}
_READ = re.compile(r"^\s*SELECT\b", re.IGNORECASE)


class U2DB(SyntheticDB):
    """Record the submitted SQL and binds before reading isolated fixture rows."""

    def __init__(self, tables):
        super().__init__(tables)
        self.fixture_errors = []

    def query(self, sql, params):
        armed_fault = self.fail_read
        try:
            sources = SOURCE.finditer(sql.replace('"', ""))
            tables = {relation(source[2]) for source in sources}
            if tables & {"school", "application"}:
                return self._analytics_query(sql, params, tables)
            return super().query(sql, params)
        except (KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error) as error:
            injected = (
                armed_fault is not None and self.fail_read is None
                and type(error) is RuntimeError and str(error) == self.failure_detail
            )
            if not injected:
                self.fixture_errors.append(type(error).__name__)
            raise

    def _analytics_query(self, sql, params, tables):
        with self._lock:
            if not _READ.match(sql):
                self._record(self.writes, sql, params, tables)
                raise ValueError("analytics fixture accepts only SELECT")
            self._record(self.queries, sql, params, tables)
            if self.fail_read in tables:
                self.fail_read = None
                raise RuntimeError(self.failure_detail)

            with closing(sqlite3.connect(":memory:")) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA temp_store = MEMORY")
                for table, fields in _ANALYTICS_TABLES.items():
                    definitions = ", ".join(
                        f"{field} {'INTEGER' if field in _INTEGER_COLUMNS else 'TEXT'}"
                        for field in fields
                    )
                    connection.execute(f"CREATE TABLE {table} ({definitions})")
                    placeholders = ", ".join("?" for _ in fields)
                    connection.executemany(
                        f"INSERT INTO {table} VALUES ({placeholders})",
                        (tuple(row[field] for field in fields) for row in self.tables[table]),
                    )
                connection.execute("PRAGMA query_only = ON")
                # Adapt only the bind syntax. SQLite executes the supplied SELECT.
                statement = BIND.sub(r":\1", sql)
                return [dict(row) for row in connection.execute(statement, params)]
