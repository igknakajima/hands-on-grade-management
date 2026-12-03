"""FastAPI entry point for the U1 student and authentication APIs."""

import logging
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as RoutingError

from . import repository
from .auth import Authentication, AuthenticationError, SESSION_DURATION, utc_now


_AUDIT = logging.getLogger(__name__)
_SUBJECTS = frozenset({"数学", "英語"})
_COOKIE = "session"
_COOKIE_ATTRIBUTES = {
    "path": "/",
    "secure": True,
    "httponly": True,
    "samesite": "lax",
}
_ERROR_CODES = {
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    422: "INVALID_INPUT",
    429: "RATE_LIMITED",
    503: "UNAVAILABLE",
}


class _RequestError(Exception):
    def __init__(self, status_code):
        super().__init__(status_code)
        self.status_code = status_code


def _error_response(status_code):
    if status_code not in _ERROR_CODES:
        status_code = 503
    return JSONResponse(
        {"error": _ERROR_CODES[status_code]},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


class _AuditedRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def audited(request):
            try:
                response = await handler(request)
            except (_RequestError, AuthenticationError) as error:
                response = _error_response(error.status_code)
            except RequestValidationError:
                response = _error_response(422)
            except Exception:
                response = _error_response(503)

            try:
                occurred_at = utc_now(request.app.state.clock)
            except Exception:
                occurred_at = datetime.now(timezone.utc)
            _AUDIT.info(
                "%s %s %d %s", request.method, self.path, response.status_code,
                occurred_at.isoformat(),
            )
            response.headers["Cache-Control"] = "no-store"
            return response

        return audited


def _check_origin_config(origin):
    if not isinstance(origin, str) or not origin.isascii() or any(char.isspace() for char in origin):
        raise ValueError("Expected an HTTPS origin")
    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError:
        raise ValueError("Expected an HTTPS origin") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or origin != f"https://{parsed.netloc}"
        or parsed.netloc.endswith(":")
        or port == 0
    ):
        raise ValueError("Expected an HTTPS origin")


async def _credentials(request):
    try:
        payload = await request.json()
    except (ValueError, RecursionError):
        raise _RequestError(422) from None
    if not isinstance(payload, dict):
        raise _RequestError(422)

    login_name = payload.get("login_name")
    password = payload.get("password")
    if (
        not isinstance(login_name, str)
        or not 1 <= len(login_name) <= 64
        or "\x00" in login_name
        or not isinstance(password, str)
    ):
        raise _RequestError(422)

    try:
        login_name.encode("utf-8")
        return login_name, password.encode("utf-8")
    except UnicodeEncodeError:
        raise _RequestError(422) from None


def create_app(*, db, clock, origin):
    """Create the U1 ASGI app using the caller's DB adapter, UTC clock and origin."""
    _check_origin_config(origin)
    auth = Authentication(db, clock)
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False,
    )
    app.state.clock = clock
    app.router.route_class = _AuditedRoute

    @app.exception_handler(RoutingError)
    async def routing_error(_request, error):
        response = _error_response(error.status_code)
        if error.status_code == 405 and error.headers and "Allow" in error.headers:
            response.headers["Allow"] = error.headers["Allow"]
        return response

    def require_origin(request):
        if request.headers.getlist("origin") != [origin]:
            raise _RequestError(403)

    def own_student(request, target_id=None):
        account = auth.current_account(request.cookies.get(_COOKIE))
        if account["role"] != "STUDENT":
            raise _RequestError(403)

        student = repository.student_for_account(db, account["account_id"])
        if student is None or (target_id is not None and student["student_id"] != target_id):
            raise _RequestError(403)
        return student

    @app.post("/api/login")
    async def login(request: Request):
        require_origin(request)
        login_name, password = await _credentials(request)
        token, role = await run_in_threadpool(
            auth.login, login_name, password, request.cookies.get(_COOKIE),
        )
        response = JSONResponse({"role": role})
        response.set_cookie(
            _COOKIE, token, max_age=int(SESSION_DURATION.total_seconds()),
            **_COOKIE_ATTRIBUTES,
        )
        return response

    @app.post("/api/logout", status_code=204, response_class=Response)
    def logout(request: Request):
        require_origin(request)
        auth.logout(request.cookies.get(_COOKIE))
        response = Response(status_code=204)
        response.delete_cookie(_COOKIE, **_COOKIE_ATTRIBUTES)
        return response

    @app.get("/api/students")
    def students(request: Request):
        student = own_student(request)
        return {
            "students": [
                {"student_id": student["student_id"], "display_name": student["display_name"]}
            ]
        }

    @app.get("/api/students/{student_id}/grades")
    def grades(request: Request, student_id: str):
        student = own_student(request, student_id)
        return {"grades": repository.grades_for_student(db, student["student_id"])}

    @app.get("/api/students/{student_id}/trend")
    def trend(request: Request, student_id: str):
        student = own_student(request, student_id)
        subjects = request.query_params.getlist("subject")
        if len(subjects) != 1 or subjects[0] not in _SUBJECTS:
            raise _RequestError(422)
        return {"points": repository.trend_for_student(db, student["student_id"], subjects[0])}

    return app
