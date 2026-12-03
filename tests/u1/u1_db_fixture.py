"""In-memory SQL row fixture and call recorder for the U1 DB interface."""

import re
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import RLock, local


PRIMARY_KEYS = {
    "account": ("account_id",),
    "student": ("student_id",),
    "guardianlink": ("parent_account_id", "student_id"),
    "exam": ("exam_id",),
    "grade": ("student_id", "exam_id", "subject"),
    "school": ("school_id",),
    "application": ("student_id", "school_id", "exam_year"),
    "session": ("token_hash",),
    "loginthrottle": ("login_name",),
}
BUSINESS_DATA = frozenset({"exam", "grade", "school", "application"})
SOURCE = re.compile(
    r"\b(from|(?:(?:left(?: outer)?|inner)\s+)?join)\s+(\w+)"
    r"(?:\s+(?:as\s+)?((?!(?:where|on|left|inner|join|order|limit|for|group)\b)\w+))?",
    re.IGNORECASE,
)
BIND = re.compile(r"%\(([A-Za-z_]\w*)\)s")

def relation(name):
    key = name.lower().replace("_", "")
    if key not in PRIMARY_KEYS and key.endswith("s"):
        key = key[:-1]
    if key not in PRIMARY_KEYS:
        raise ValueError(f"Unrecognized fixture relation: {name}")
    return key


def qualified(row, alias):
    return {**row, **{f"{alias}.{key}": value for key, value in row.items()}}


def split_sql(text, delimiter):
    """Split a clause at top-level delimiters, leaving groups and literals intact."""
    tokens = re.split(r"('(?:''|[^'])*'|[()]|" + delimiter + ")", text, flags=re.I)
    level = 0
    parts, part = [], []
    for token in tokens:
        if token == "(":
            level += 1
        elif token == ")":
            level -= 1
        if level == 0 and re.fullmatch(delimiter, token, re.I):
            parts.append("".join(part).strip())
            part = []
        else:
            part.append(token)
    return [*parts, "".join(part).strip()]


def operand(text, row, params):
    text = text.strip()
    bound = BIND.fullmatch(text)
    if bound:
        return params[bound[1]]
    if text.lower() in {"null", "true", "false"}:
        return {"null": None, "true": True, "false": False}[text.lower()]
    if len(text) >= 2 and text.startswith("'") and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    arithmetic = re.fullmatch(r"(.+?)\s*([+-])\s*(\d+)", text)
    if arithmetic:
        return operand(arithmetic[1], row, params) + int(arithmetic[2] + arithmetic[3])
    key = text.lower()
    if key not in row:
        raise ValueError(f"Unsupported fixture SQL operand: {text}")
    return row[key]


def predicate(text, row, params):
    text = text.strip()
    if not text:
        return True
    for delimiter, combine in ((r"\bOR\b", any), (r"\bAND\b", all)):
        parts = split_sql(text, delimiter)
        if len(parts) > 1:
            return combine(predicate(part, row, params) for part in parts)
    if text.startswith("(") and text.endswith(")"):
        return predicate(text[1:-1], row, params)
    is_check = re.fullmatch(r"(.+?)\s+is\s+(not\s+)?(null|true|false)", text, re.I)
    if is_check:
        same = operand(is_check[1], row, params) is operand(is_check[3], row, params)
        return same != bool(is_check[2])
    in_check = re.fullmatch(r"(.+?)\s+(not\s+)?in\s*\((.+)\)", text, re.I)
    if in_check:
        value = operand(in_check[1], row, params)
        alternatives = [operand(item, row, params) for item in split_sql(in_check[3], ",")]
        if value is None or (value not in alternatives and None in alternatives):
            return False
        return (value in alternatives) != bool(in_check[2])
    comparison = re.fullmatch(r"(.+?)\s*(>=|<=|<>|!=|=|>|<)\s*(.+)", text)
    if not comparison:
        return operand(text, row, params) is True
    left, right = (operand(comparison[i], row, params) for i in (1, 3))
    if left is None or right is None:
        return False
    match comparison[2]:
        case "=":
            return left == right
        case "<>" | "!=":
            return left != right
        case ">":
            return left > right
        case "<":
            return left < right
        case ">=":
            return left >= right
        case "<=":
            return left <= right


@dataclass(frozen=True)
class Call:
    sql: str
    binds: dict
    relations: frozenset
    login_name: str | None
    transaction_id: int | None
    sequence: int
    throttle_targets: tuple = ()
    throttle_changes: tuple = ()
    throttle_decisions: tuple = ()


class SyntheticDB:
    """Record adapter calls and supply rows from the fixed synthetic tables.

    Row selection and technical writes follow the supplied statements. This
    fixture has no authentication, authorization, or throttle policy.
    """

    def __init__(self, tables):
        self.tables = deepcopy(tables)
        self.queries = []
        self.writes = []
        self.transacted_logins = []
        self.fail_read = None
        self.failure_detail = "synthetic adapter detail: never expose"
        self._lock = RLock()
        self._scope = local()
        self._transaction_counter = 0
        self._call_counter = 0

    def clear_calls(self):
        self.queries.clear()
        self.writes.clear()
        self.transacted_logins.clear()

    @property
    def business_reads(self):
        return [call for call in self.queries if call.relations & BUSINESS_DATA]

    @contextmanager
    def transaction(self, *, login_name=None):
        with self._lock:
            self.transacted_logins.append(login_name)
            previous = getattr(self._scope, "login_name", None)
            previous_transaction = getattr(self._scope, "transaction_id", None)
            self._scope.login_name = login_name if login_name is not None else previous
            self._transaction_counter += 1
            self._scope.transaction_id = self._transaction_counter
            tables = deepcopy(self.tables)
            try:
                yield self
            except BaseException:
                self.tables = tables
                raise
            finally:
                self._scope.login_name = previous
                self._scope.transaction_id = previous_transaction

    def _record(self, calls, sql, params, relations):
        self._call_counter += 1
        calls.append(
            Call(sql, dict(params), frozenset(relations), getattr(self._scope, "login_name", None),
                 getattr(self._scope, "transaction_id", None), self._call_counter)
        )

    def query(self, sql, params):
        statement = " ".join(sql.replace('"', "").strip().rstrip(";").split())
        if not statement.lower().startswith("select "):
            with self._lock:
                self._record(self.writes, sql, params, ())
            raise ValueError("The fixture query interface is read-only")
        sources = list(SOURCE.finditer(statement))
        sources_and_tables = [(source, relation(source[2])) for source in sources]
        with self._lock:
            relations = {table for _, table in sources_and_tables}
            self._record(self.queries, sql, params, relations)
            if self.fail_read in relations:
                self.fail_read = None
                raise RuntimeError(self.failure_detail)
            if not sources:
                raise ValueError("Fixture query expects a SELECT over supplied tables")

            first, table = sources_and_tables[0]
            rows = [qualified(row, (first[3] or first[2]).lower()) for row in self.tables[table]]
            for index, (source, table) in enumerate(sources_and_tables[1:], start=1):
                alias = (source[3] or source[2]).lower()
                end = sources[index + 1].start() if index + 1 < len(sources) else len(statement)
                condition = re.match(
                    r"\s+on\s+(.+?)(?=\s+(?:where|order by|limit|for update)\b|$)",
                    statement[source.end():end],
                    re.I,
                )
                if condition is None:
                    raise ValueError("Fixture JOIN needs an ON clause")
                matched = []
                for left in rows:
                    count = len(matched)
                    for right in self.tables[table]:
                        joined = {**qualified(right, alias), **left}
                        if predicate(condition[1], joined, params):
                            matched.append(joined)
                    if len(matched) == count and source[1].lower().startswith("left"):
                        columns = next(iter(self.tables[table]), {})
                        missing = {column: None for column in columns}
                        matched.append({**qualified(missing, alias), **left})
                rows = matched

            where = re.search(r"\bwhere\s+(.+?)(?=\s+(?:order by|limit|for update)\b|$)", statement, re.I)
            if where:
                rows = [row for row in rows if predicate(where[1], row, params)]

            absent_probe = None
            if "loginthrottle" in relations:
                # Selected rows supply actual keys, even if SELECT omits login_name.
                alias = next((source[3] or source[2]).lower()
                             for source, table in sources_and_tables if table == "loginthrottle")
                key = f"{alias}.login_name"
                targets = {row[key] for row in rows if row.get(key) is not None}
                # A missing row can still be the intended subject of a decision read.
                # Evaluate the existing predicate on a counterfactual empty-state row
                # and a distinct login; never insert probe rows into the fixture.
                requested = getattr(self._scope, "login_name", None)
                if not targets and requested is not None and len(sources_and_tables) == 1 and where:
                    probe = {"login_name": requested, "failure_count": 0, "blocked_until": None}
                    other = {**probe, "login_name": requested + "_OBSERVATION_OTHER"}
                    try:
                        if (predicate(where[1], qualified(probe, alias), params)
                                and not predicate(where[1], qualified(other, alias), params)):
                            targets.add(requested)
                            absent_probe = qualified(probe, alias)
                    except (ValueError, KeyError, TypeError):
                        pass  # Unobservable selection remains unproven, not inferred from the label.
                self.queries[-1] = replace(self.queries[-1], throttle_targets=tuple(sorted(targets)))

            columns = statement[len("select "):first.start()].strip()
            distinct = columns.lower().startswith("distinct ")
            if distinct:
                columns = columns[len("distinct "):]
            order = re.search(r"\border by\s+(.+?)(?=\s+(?:limit|for update)\b|$)", statement, re.I)
            if order:
                for sort_term in reversed(split_sql(order[1], ",")):
                    column, *direction = sort_term.split()
                    rows.sort(
                        key=lambda row: operand(
                            column, {**self._project(columns, row, params), **row}, params
                        ),
                        reverse=bool(direction and direction[0].lower() == "desc"),
                    )
            results = [self._project(columns, row, params) for row in rows]
            projected_results = results
            if distinct:
                unique = []
                for row in results:
                    if row not in unique:
                        unique.append(row)
                results = unique
            limit = re.search(r"\blimit\s+(\d+)\b", statement, re.I)
            results = results[:int(limit[1])] if limit else results
            if "loginthrottle" in relations:
                # Observe only the state actually returned by the existing
                # projection, not a key-only read or a discarded result row.
                decisions = []
                for row, result in zip(rows, projected_results):
                    if any(result is returned for returned in results):
                        target = row.get(key)
                        fields = self._projected_throttle_fields(columns, row, params, alias)
                        if target is not None and fields:
                            decisions.append((target, fields, tuple(row[f"{alias}.{field}"]
                                                                     for field in fields)))
                # A proven absent target returns no row. The counterfactual
                # projection only establishes what state the query requests;
                # it does not fabricate a returned row or a database write.
                if absent_probe is not None and not rows and (not limit or int(limit[1]) > 0):
                    fields = self._projected_throttle_fields(columns, absent_probe, params, alias)
                    if fields:
                        decisions.append((requested, fields, None))
                self.queries[-1] = replace(self.queries[-1], throttle_decisions=tuple(decisions))
            return results

    @classmethod
    def _projected_throttle_fields(cls, columns, row, params, alias):
        origins = {}
        cls._project(columns, row, params, origins=origins)
        # The physical state fields are already fixed; output names, aliases,
        # wildcard versus explicit projection and column order are not fixed.
        sources = set(origins.values())
        fields = []
        for field in ("failure_count", "blocked_until"):
            qualified_field = f"{alias}.{field}"
            unique_unqualified = [key for key in row if key.endswith(f".{field}")] == [qualified_field]
            if qualified_field in sources or (unique_unqualified and field in sources):
                fields.append(field)
        return tuple(fields)

    @staticmethod
    def _project(columns, row, params, *, origins=None):
        projected = {}
        for column in split_sql(columns, ","):
            expression, *aliases = re.split(r"\s+as\s+", column, maxsplit=1, flags=re.I)
            if expression == "*":
                selected = {key: value for key, value in row.items() if "." not in key}
                projected.update(selected)
                if origins is not None:
                    origins.update({key: key for key in selected})
            elif expression.endswith(".*"):
                prefix = expression[:-1].lower()
                selected = {key[len(prefix):]: value for key, value in row.items() if key.startswith(prefix)}
                projected.update(selected)
                if origins is not None:
                    origins.update({key: prefix + key for key in selected})
            else:
                name = aliases[0] if aliases else expression.rsplit(".", 1)[-1]
                projected[name.lower()] = operand(expression, row, params)
                if origins is not None:
                    source = expression.strip().lower()
                    origins[name.lower()] = source if source in row else None
        return projected

    def execute(self, sql, params):
        statement = " ".join(sql.replace('"', "").strip().rstrip(";").split())
        operation = re.match(r"(insert into|update|delete from)\s+(\w+)\b", statement, re.I)
        if not operation:
            with self._lock:
                self._record(self.writes, sql, params, ())
            raise ValueError("Unsupported fixture write statement")
        verb, table = operation[1].lower(), relation(operation[2])
        with self._lock:
            self._record(self.writes, sql, params, {table})
            if table not in {"session", "loginthrottle"}:
                raise ValueError("Business and seed writes are prohibited")
            rows = self.tables[table]
            before = ({row["login_name"]: deepcopy(row) for row in rows}
                      if table == "loginthrottle" else None)
            try:
                if verb == "insert into":
                    return self._insert(table, rows, statement[operation.end():].strip(), params)
                where = re.search(r"\bwhere\s+(.+)$", statement, re.I)
                if where is None:
                    raise ValueError("Technical writes require a WHERE clause")
                affected = [row for row in rows if predicate(where[1], row, params)]
                if verb == "delete from":
                    for row in affected:
                        rows.remove(row)
                else:
                    assignments = re.split(r"\bset\b", statement[:where.start()], maxsplit=1, flags=re.I)[1]
                    for row in affected:
                        row.update(self._assignments(assignments, row, params))
                return len(affected)
            finally:
                if before is not None:
                    after = {row["login_name"]: deepcopy(row) for row in rows}
                    changes = tuple((key, before.get(key), after.get(key))
                                    for key in sorted(before.keys() | after.keys())
                                    if before.get(key) != after.get(key))
                    self.writes[-1] = replace(self.writes[-1], throttle_changes=changes)

    @staticmethod
    def _assignments(assignments, row, params):
        updated = {}
        for assignment in split_sql(assignments, ","):
            column, value = assignment.split("=", 1)
            updated[column.strip().lower()] = operand(value, row, params)
        return updated

    def _insert(self, table, rows, statement, params):
        values_clause = re.split(r"\s+on conflict\b", statement, maxsplit=1, flags=re.I)[0]
        insert = re.fullmatch(r"\((.+?)\)\s+values\s*\((.+)\)", values_clause, re.I)
        if insert is None:
            raise ValueError("Unsupported technical INSERT")
        values = insert[2]
        row = {
            field.strip().lower(): operand(value, {}, params)
            for field, value in zip(insert[1].split(","), split_sql(values, ","), strict=True)
        }
        nullable = "revoked_at" if table == "session" else "blocked_until"
        row.setdefault(nullable, None)
        key_columns = PRIMARY_KEYS[table]
        existing = next((old for old in rows if all(old[col] == row[col] for col in key_columns)), None)
        if existing is None:
            rows.append(row)
            return 1
        if re.search(r"\bon conflict\b.*\bdo nothing\b", statement, re.I):
            return 0
        update = re.search(r"\bon conflict\b.*\bdo update set\s+(.+)", statement, re.I)
        if update is None:
            raise ValueError("Duplicate synthetic technical key")
        excluded = {f"excluded.{column}": value for column, value in row.items()}
        current = qualified(existing, table)
        existing.update(self._assignments(update[1], {**current, **excluded}, params))
        return 1


