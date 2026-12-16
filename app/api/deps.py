"""FastAPI dependencies. `current_tenant` is the one place school groups are kept apart.

Every tenant route sits on a router that depends on `current_tenant`, so no route can skip it.
Routes then reach data only through `TenantRepo`, which is bound to the checked tenant and adds it
to every query, so a route cannot ask for another group's rows either.
"""

import hmac
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Header, Request
from psycopg import Connection

from app.api.schemas import DATASET_PATTERN
from app.db.repo import TenantRepo
from app.errors import Problem, not_found
from app.logging import tenant_var


class ApiKeys:
    """Maps API keys to school groups. Production would store hashed keys in a table (see the ADR)."""

    def __init__(self, keys: dict[str, str]) -> None:
        self._keys = dict(keys)

    @classmethod
    def from_file(cls, path: Path) -> "ApiKeys":
        data = json.loads(Path(path).read_text())
        if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
            raise ValueError(f"{path} must be a JSON object mapping API keys to school group names")
        return cls(data)

    def tenant_for(self, key: str | None) -> str | None:
        if not key:
            return None
        found = None
        for known, tenant in self._keys.items():
            # compare_digest takes the same time however much of the key matches, so response
            # times cannot be used to guess a key character by character.
            if hmac.compare_digest(known.encode(), key.encode()):
                found = tenant
        return found


async def current_tenant(request: Request, tenant: str, x_api_key: Annotated[str | None, Header()] = None) -> str:
    """The school group calling: 401 without a valid key, 404 on any other group's path.

    Async on purpose: it runs in the request's own context, so the tenant it records is seen by
    the route, its logs and the request middleware.
    """
    owner = request.app.state.api_keys.tenant_for(x_api_key)
    if owner is None:
        raise Problem(
            401,
            "unauthorized",
            "Missing or unknown API key",
            "Send your school group's API key in the X-Api-Key header.",
        )
    if owner != tenant:
        # The same answer as for something that does not exist, so a key can never confirm
        # that another school group, or its data, exists.
        raise not_found("No such resource for this school group.")
    tenant_var.set(tenant)
    request.state.tenant = tenant
    return tenant


_DATASET = re.compile(DATASET_PATTERN)


def dataset_name(dataset: str) -> str:
    """A dataset name from a path. Datasets are named by the same rule as in POST /suggestions, so a
    name that breaks it cannot have versions or builds: 404, before it reaches any query. This also
    keeps out characters PostgreSQL cannot store at all (NUL), which would otherwise be a 500."""
    if not _DATASET.fullmatch(dataset):
        raise not_found("No such dataset for this school group.")
    return dataset


def get_conn(request: Request) -> Iterator[Connection]:
    """A pooled connection for this request: committed if the route succeeds, rolled back if not."""
    with request.app.state.pool.connection() as conn:
        yield conn


TenantDep = Annotated[str, Depends(current_tenant)]
DatasetDep = Annotated[str, Depends(dataset_name)]
# scope="function": the connection is committed and returned when the route function ends, before
# the response is sent. With the default ("request") the commit would run after the client already
# has its 201, so a fast client's next request could miss what it was just told was saved, and a
# failed commit could follow a success response.
ConnDep = Annotated[Connection, Depends(get_conn, scope="function")]


def tenant_repo(tenant: TenantDep, conn: ConnDep) -> TenantRepo:
    return TenantRepo(conn, tenant)


RepoDep = Annotated[TenantRepo, Depends(tenant_repo)]
