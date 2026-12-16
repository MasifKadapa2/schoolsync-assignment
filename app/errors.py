"""Errors as application/problem+json (RFC 9457), with a message a person can act on.

Code anywhere raises `Problem(status, code, title, detail)`; the handlers here turn it, FastAPI's
validation errors and Starlette's routing errors into the same JSON shape:

    {"type": "https://schoolsync.dev/problems/not_built", "title": "...", "status": 409,
     "detail": "...", "request_id": "..."}

Unexpected exceptions never reach the client: the request middleware logs them with their stack
trace and answers with a plain 500 problem (app/middleware.py).
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_TYPE_BASE = "https://schoolsync.dev/problems/"
PROBLEM_MEDIA_TYPE = "application/problem+json"


class Problem(Exception):
    """An error the client can act on. `code` becomes the last part of the problem's `type`."""

    def __init__(self, status: int, code: str, title: str, detail: str, **extra: Any) -> None:
        super().__init__(f"{status} {code}: {detail}")
        self.status, self.code, self.title, self.detail, self.extra = status, code, title, detail, extra


class BodyTooLarge(Exception):
    """Raised while reading a request body that is over the size limit."""


def body_too_large(limit_bytes: int, request_id: str | None) -> JSONResponse:
    detail = f"Send at most {limit_bytes // 1024} KiB."
    return problem_response(413, "body_too_large", "Request body too large", detail, request_id)


def not_found(detail: str) -> Problem:
    return Problem(404, "not_found", "Not found", detail)


def problem_response(
    status: int, code: str, title: str, detail: str, request_id: str | None = None, **extra: Any
) -> JSONResponse:
    body: dict[str, Any] = {"type": PROBLEM_TYPE_BASE + code, "title": title, "status": status, "detail": detail}
    if request_id:
        body["request_id"] = request_id
    body.update(extra)
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA_TYPE, headers=headers)


def _request_id(request: Request) -> str | None:
    return request.scope.get("state", {}).get("request_id")


# Validation errors on these routes (by route name: the function's name) get a more specific
# code than invalid_request. Names, not paths: a route included from a sub-router keeps its
# short path ("/suggestions"), so the full path is not reliably there.
_VALIDATION_CODES = {
    "create_suggestion": "invalid_suggestion",
    "approve_suggestion": "invalid_approval",
}


def _describe(error: dict[str, Any]) -> str:
    where = ".".join(str(part) for part in error.get("loc", ()) if part != "body") or "request"
    message = str(error.get("msg", "is invalid")).removeprefix("Value error, ")
    return f"{where}: {message}"


async def _handle_problem(request: Request, exc: Problem) -> JSONResponse:
    return problem_response(exc.status, exc.code, exc.title, exc.detail, _request_id(request), **exc.extra)


async def _handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    route = request.scope.get("route")
    code = _VALIDATION_CODES.get(getattr(route, "name", ""), "invalid_request")
    # Echo where and what, never the submitted values themselves.
    listed = [{"loc": list(e.get("loc", ())), "msg": _describe(e).split(": ", 1)[1]} for e in errors]
    detail = "; ".join(_describe(e) for e in errors[:5]) + (f" (and {len(errors) - 5} more)" if len(errors) > 5 else "")
    return problem_response(422, code, "Invalid request", detail, _request_id(request), errors=listed)


_HTTP_TITLES = {404: ("not_found", "Not found"), 405: ("method_not_allowed", "Method not allowed")}


async def _handle_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if isinstance(exc.__cause__, BodyTooLarge):  # FastAPI wraps errors raised while reading the body
        return body_too_large(request.app.state.settings.max_body_bytes, _request_id(request))
    code, title = _HTTP_TITLES.get(exc.status_code, ("http_error", "Request failed"))
    detail = "No such resource." if exc.status_code == 404 else str(exc.detail)
    return problem_response(exc.status_code, code, title, detail, _request_id(request))


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(Problem, _handle_problem)
    app.add_exception_handler(RequestValidationError, _handle_validation)
    app.add_exception_handler(StarletteHTTPException, _handle_http)
