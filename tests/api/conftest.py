import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEYS = {tenant: key for key, tenant in json.loads((ROOT / "seed" / "tenants.json").read_text()).items()}
GV, SR = "green_valley", "sunrise"


def headers(tenant: str) -> dict[str, str]:
    return {"X-Api-Key": KEYS[tenant]}
