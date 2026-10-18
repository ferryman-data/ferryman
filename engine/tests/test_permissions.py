import json
import os
from pathlib import Path

import pytest

from dataroute.enums import UserRole
from dataroute.permissions import (
    ALL_PERMISSIONS,
    IMPLIES,
    ROLE_PERMISSIONS,
    missing_implied,
    permissions_for,
)

CATALOG = {
    "pipelines:view", "pipelines:create", "pipelines:update", "pipelines:operate",
    "pipelines:delete",
    "connections:view", "connections:create", "connections:update", "connections:delete",
    "connections:test", "connections:use",
    "runs:view",
    "users:view", "users:manage",
    "audit:view",
}

MEMBER = {
    "pipelines:view", "pipelines:create", "pipelines:update", "pipelines:operate",
    "connections:view", "connections:use",
    "runs:view",
}


def test_the_catalog_is_exactly_the_agreed_permissions():
    assert set(ALL_PERMISSIONS) == CATALOG


def test_an_admin_holds_every_permission():
    assert permissions_for(UserRole.ADMIN) == frozenset(CATALOG)


def test_a_member_holds_exactly_the_agreed_set():
    assert permissions_for(UserRole.MEMBER) == frozenset(MEMBER)


def test_a_member_cannot_delete_manage_users_or_read_the_audit_log():
    held = permissions_for(UserRole.MEMBER)
    assert not held & {
        "pipelines:delete", "connections:create", "connections:update", "connections:delete",
        "connections:test", "users:view", "users:manage", "audit:view",
    }


def test_every_role_is_defined():
    assert set(ROLE_PERMISSIONS) == set(UserRole)


def test_a_role_nobody_defined_holds_nothing():
    assert permissions_for("SUPERUSER") == frozenset()
    assert permissions_for(None) == frozenset()


@pytest.mark.parametrize("role", list(UserRole))
def test_a_role_never_grants_an_action_without_what_it_needs(role):
    # Holding delete without view is a role that can delete what it cannot see.
    assert missing_implied(permissions_for(role)) == {}


def test_missing_implied_names_what_is_absent():
    assert missing_implied({"pipelines:delete"}) == {"pipelines:delete": {"pipelines:view"}}
    assert missing_implied({"pipelines:view"}) == {"pipelines:view": {"runs:view"}}
    assert missing_implied({"pipelines:view", "runs:view"}) == {}


def test_the_implications_only_name_real_permissions():
    for needed in IMPLIES.values():
        assert needed <= set(ALL_PERMISSIONS)
    assert set(IMPLIES) <= set(ALL_PERMISSIONS)


def test_creating_a_pipeline_needs_to_use_a_connection_and_see_pipelines():
    assert IMPLIES["pipelines:create"] >= {"pipelines:view", "connections:use"}


def test_using_a_connection_needs_to_see_it():
    assert "connections:view" in IMPLIES["connections:use"]


def test_operating_a_pipeline_needs_to_see_its_runs():
    assert "runs:view" in IMPLIES["pipelines:view"]


# The SPA's tests build a signed-in user from web/src/auth/permissions.contract.json, so the
# roles they exercise are the roles the server enforces. Regenerate after an intended change:
#   DATAROUTE_UPDATE_CONTRACT=1 uv run pytest tests/test_permissions.py
_CONTRACT = Path(__file__).resolve().parents[2] / "web/src/auth/permissions.contract.json"


def test_the_web_contract_matches_the_roles():
    live = {
        "all": sorted(ALL_PERMISSIONS),
        "roles": {role.value: sorted(permissions_for(role)) for role in UserRole},
    }
    if os.environ.get("DATAROUTE_UPDATE_CONTRACT"):
        _CONTRACT.write_text(json.dumps(live, indent=2) + "\n")
    assert json.loads(_CONTRACT.read_text()) == live, (
        f"{_CONTRACT.name} is out of date with permissions.py; regenerate it (see the comment "
        "above) and make sure the web tests still pass"
    )
