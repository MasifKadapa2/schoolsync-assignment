import json
import logging

import pytest

from app.api.deps import ApiKeys
from app.logging import JsonFormatter, request_id_var, tenant_var


def test_log_lines_are_json_with_request_id_tenant_and_extras():
    record = logging.LogRecord("schoolsync.test", logging.INFO, __file__, 1, "built %s rows", (3,), None)
    record.job_id = "j-1"
    id_token, tenant_token = request_id_var.set("req-1"), tenant_var.set("green_valley")
    try:
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(id_token)
        tenant_var.reset(tenant_token)

    assert line["msg"] == "built 3 rows"
    assert (line["level"], line["logger"]) == ("INFO", "schoolsync.test")
    assert (line["request_id"], line["tenant"], line["job_id"]) == ("req-1", "green_valley", "j-1")
    assert line["ts"].endswith("Z")


def test_a_logged_exception_keeps_its_stack_trace_in_the_log():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", (), __import__("sys").exc_info())
    assert "ValueError: boom" in json.loads(JsonFormatter().format(record))["exc_info"]


def test_api_keys_map_to_their_school_group_only():
    keys = ApiKeys({"gv_key": "green_valley", "sr_key": "sunrise"})
    assert keys.tenant_for("gv_key") == "green_valley"
    assert keys.tenant_for("sr_key") == "sunrise"
    for wrong in (None, "", "gv_ke", "gv_key ", "GV_KEY", "sunrise"):
        assert keys.tenant_for(wrong) is None


def test_a_malformed_keys_file_is_refused(tmp_path):
    bad = tmp_path / "tenants.json"
    bad.write_text('["not", "a", "mapping"]')
    with pytest.raises(ValueError, match="mapping API keys"):
        ApiKeys.from_file(bad)
