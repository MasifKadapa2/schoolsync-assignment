"""The tenant gate, problem+json errors, request IDs and request logs."""

import logging

import pytest

from tests.api.conftest import GV, KEYS, SR, headers

PROBLEM = "application/problem+json"
VERSIONS = "/v1/tenants/{tenant}/datasets/students/versions"


def assert_problem(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith(PROBLEM)
    body = response.json()
    assert {"type", "title", "status", "detail"} <= body.keys()
    assert body["type"].endswith(f"/{code}")
    assert body["status"] == status
    assert "Traceback" not in response.text
    return body


@pytest.mark.parametrize("key", [None, "", "gv_live_wrong", KEYS[GV] + "x", KEYS[GV][:-1]])
def test_missing_or_unknown_key_is_401(client, key):
    sent = {} if key is None else {"X-Api-Key": key}
    body = assert_problem(client.get(VERSIONS.format(tenant=GV), headers=sent), 401, "unauthorized")
    assert "X-Api-Key" in body["detail"]


def test_a_key_is_checked_before_the_tenant(client):
    """No key on another group's path is still 401: nothing is revealed before the key is valid."""
    assert_problem(client.get(VERSIONS.format(tenant=SR)), 401, "unauthorized")


@pytest.mark.parametrize("path_tenant", [SR, "no_such_group", "GREEN_VALLEY"])
def test_another_groups_path_is_404_never_403(client, path_tenant):
    response = client.get(VERSIONS.format(tenant=path_tenant), headers=headers(GV))
    body = assert_problem(response, 404, "not_found")
    assert path_tenant not in body["detail"]  # the answer does not even echo the other group's name


def test_the_answer_for_another_group_matches_a_missing_dataset(client):
    """A key cannot tell "exists but not yours" from "does not exist"."""
    other_group = client.get(VERSIONS.format(tenant=SR), headers=headers(GV))
    missing = client.get(f"/v1/tenants/{GV}/datasets/no_such_dataset/versions", headers=headers(GV))
    assert other_group.status_code == missing.status_code == 404


def test_unknown_routes_and_methods_answer_in_problem_json(client):
    assert_problem(client.get("/v1/nothing-here"), 404, "not_found")
    assert_problem(client.delete("/health"), 405, "method_not_allowed")


def test_validation_errors_say_where_and_what(client):
    response = client.get(f"/v1/tenants/{GV}/datasets/students/versions/one", headers=headers(GV))
    body = assert_problem(response, 422, "invalid_request")
    assert "path.version" in body["detail"]
    assert body["errors"][0]["loc"] == ["path", "version"]


def test_a_crash_is_a_plain_500_with_a_request_id_and_no_stack_trace(app, client, caplog):
    def boom() -> None:
        raise RuntimeError("secret internal detail")

    app.router.add_api_route("/test-only/boom", boom)
    try:
        response = client.get("/test-only/boom")  # the middleware catches it; nothing reaches the client
    finally:
        app.router.routes.pop()

    body = assert_problem(response, 500, "internal_error")
    assert "secret internal detail" not in response.text
    assert body["request_id"] == response.headers["x-request-id"]
    assert body["request_id"] in body["detail"]
    crash = [r for r in caplog.records if r.getMessage() == "unhandled error"]
    assert crash and crash[0].exc_info  # the stack trace goes to the log instead


def test_too_large_a_body_is_413(client, app):
    limit = app.state.settings.max_body_bytes
    response = client.post(
        f"/v1/tenants/{GV}/suggestions",
        content=b"x" * (limit + 1),
        headers=headers(GV) | {"Content-Type": "text/plain"},
    )
    assert_problem(response, 413, "body_too_large")


def test_every_response_has_a_request_id(client):
    generated = client.get("/health").headers["x-request-id"]
    assert len(generated) == 32
    assert client.get("/health", headers={"X-Request-ID": "trace-123"}).headers["x-request-id"] == "trace-123"
    forged = client.get("/health", headers={"X-Request-ID": 'x" injected="1'}).headers["x-request-id"]
    assert forged != 'x" injected="1'  # an unsafe ID is replaced, so it cannot forge log lines


def test_each_request_is_logged_with_its_tenant_and_status(client, caplog):
    caplog.set_level(logging.INFO, logger="schoolsync.http")
    client.get(f"/v1/tenants/{GV}/datasets/zz_absent/versions", headers=headers(GV) | {"X-Request-ID": "log-check"})

    line = next(r for r in caplog.records if r.name == "schoolsync.http" and r.request_id == "log-check")
    assert (line.tenant, line.method, line.status) == (GV, "GET", 404)
    assert line.path == "/v1/tenants/green_valley/datasets/zz_absent/versions"
