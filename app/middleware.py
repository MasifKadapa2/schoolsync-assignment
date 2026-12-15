"""The request middleware: wraps every request, whatever its route.

- gives the request an ID (or keeps a safe one the client sent) and returns it as X-Request-ID;
- refuses bodies over the size limit with 413;
- logs one JSON line per request: method, path, status, duration, tenant;
- turns any unexpected exception into a plain 500 problem, logging the stack trace but never
  sending it to the client.

Written as plain ASGI rather than Starlette's BaseHTTPMiddleware: it is faster and keeps one
context for the whole request, so the tenant set by the route's dependency is in this log line.
"""

import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import BodyTooLarge, body_too_large, problem_response
from app.logging import request_id_var, tenant_var

log = logging.getLogger("schoolsync.http")

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")  # anything else could forge log lines


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app, self.max_body_bytes = app, max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        offered = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = offered if _SAFE_REQUEST_ID.match(offered) else uuid.uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        id_token, tenant_token = request_id_var.set(request_id), tenant_var.set(None)

        started, status = time.perf_counter(), 500
        response_started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status, response_started = message["status"], True
                message.setdefault("headers", [])
                if not any(name.lower() == b"x-request-id" for name, _ in message["headers"]):
                    message["headers"] = [*message["headers"], (b"x-request-id", request_id.encode())]
            await send(message)

        received = 0

        async def receive_limited() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    raise BodyTooLarge
            return message

        try:
            declared = headers.get(b"content-length", b"")
            if declared.isdigit() and int(declared) > self.max_body_bytes:
                raise BodyTooLarge
            await self.app(scope, receive_limited, send_with_id)
        except BodyTooLarge:
            if not response_started:
                await body_too_large(self.max_body_bytes, request_id)(scope, receive, send_with_id)
        except Exception:
            log.exception("unhandled error", extra={"method": scope["method"], "path": scope["path"]})
            if not response_started:
                response = problem_response(
                    500,
                    "internal_error",
                    "Internal error",
                    f"Something went wrong on our side. Quote request ID {request_id} when reporting it.",
                    request_id,
                )
                await response(scope, receive, send_with_id)
        finally:
            log.info(
                "request",
                extra={
                    "request_id": request_id,
                    "tenant": state.get("tenant") or tenant_var.get(),
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            request_id_var.reset(id_token)
            tenant_var.reset(tenant_token)
