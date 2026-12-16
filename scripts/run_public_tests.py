"""Run the given public tests (tests/public) against a running service.

The public tests call the service over HTTP and also write small datasets straight into
DATABASE_URL, so the service they call must use that same database. By default this script
therefore starts its own service on a spare port, with the service's own settings, and stops it
afterwards. Set BASE_URL to test a service you started yourself instead (then make sure it uses
DATABASE_URL). Extra arguments go to pytest:

    .venv/bin/python scripts/run_public_tests.py -k join
"""

import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402  (needs the path above)


def wait_until_healthy(base_url: str, seconds: float = 15) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1):  # noqa: S310 (our own http URL)
                return True
        except OSError:
            time.sleep(0.1)
    return False


def main(pytest_args: list[str]) -> int:
    env = {**os.environ, "DATABASE_URL": Settings().database_url}  # environment first, then .env
    pytest = [sys.executable, "-m", "pytest", str(ROOT / "tests" / "public"), *pytest_args]

    if os.environ.get("BASE_URL"):
        print(f"Using the service at {env['BASE_URL']}", flush=True)
        return subprocess.run(pytest, env=env, cwd=ROOT, check=False).returncode  # noqa: S603

    port = os.environ.get("PUBLIC_TESTS_PORT", "8765")
    env["BASE_URL"] = f"http://127.0.0.1:{port}"
    log = tempfile.NamedTemporaryFile(prefix="schoolsync-public-tests-", suffix=".log", delete=False)  # noqa: SIM115
    server = subprocess.Popen(  # noqa: S603 (fixed command)
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            port,
            "--no-access-log",
        ],  # fmt: skip
        env=env,
        cwd=ROOT,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        if not wait_until_healthy(env["BASE_URL"]):
            print(f"The service did not start; its log:\n{Path(log.name).read_text()}", file=sys.stderr)
            return 1
        print(f"Started a service for the public tests at {env['BASE_URL']} (log: {log.name})", flush=True)
        return subprocess.run(pytest, env=env, cwd=ROOT, check=False).returncode  # noqa: S603
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
