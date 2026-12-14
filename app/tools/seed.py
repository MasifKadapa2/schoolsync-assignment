"""Load seed data with the starter's unchanged loader, using the service's settings.

The loader reads DATABASE_URL only from the real environment. This wrapper resolves it the same
way the service does (environment first, then .env) and passes it on, so `make seed` always
loads into the database the service uses.

    python -m app.tools.seed --term 1
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from app.config import Settings

LOADER = Path(__file__).resolve().parents[2] / "seed" / "load_seed.py"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--term", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()

    env = {**os.environ, "DATABASE_URL": Settings().database_url}
    command = [sys.executable, str(LOADER), "--term", str(args.term)]
    return subprocess.run(command, env=env, check=False).returncode  # noqa: S603 (fixed command)


if __name__ == "__main__":
    raise SystemExit(main())
