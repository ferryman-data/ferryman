import json
import os
from pathlib import Path

import pytest

from ferryman.enums import UserRole
from ferryman.permissions import (
    ALL_PERMISSIONS,
    IMPLIES,
    KEY_GRANTABLE,
    ROLE_PERMISSIONS,
    missing_implied,
)

CATALOG = {
    "pipelines:view",
    "pipelines:create",
    "pipelines:update",
    "pipelines:operate",
    "pipelines:delete",
    "pipelines:override_key",
    "jobs:view",
    "jobs:create",
    "jobs:update",
    "jobs:operate",
    "jobs:delete",
    "jobs:sql",
    "connections:view",
    "connections:create",
    "connections:update",
    "connections:delete",
    "connections:test",
    "connections:use",
    "runs:view",
    "users:view",
    "users:create",
    "users:update",
    "users:set_role",
    "users:delete",
    "roles:view",
    "roles:create",
    "roles:update",
    "roles:delete",
    "teams:view",
    "teams:create",
    "teams:update",
    "teams:delete",
    "audit:view",
    "processes:view",
    "alerts:view",
    "alerts:create",
    "alerts:update",
    "alerts:delete",
    "api_keys:view",
    "api_keys:create",
    "api_keys:revoke",
    "organization:update",
    "cloud_credentials:view",
    "cloud_credentials:create",
    "cloud_credentials:update",
    "cloud_credentials:delete",
    "secret_stores:view",
    "secret_stores:create",
    "secret_stores:update",
    "secret_stores:delete",
}

MEMBER = {
    "pipelines:view",
    "pipelines:create",
    "pipelines:update",
    "pipelines:operate",
    "jobs:view",
    "jobs:create",
    "jobs:update",
    "jobs:operate",
    "connections:view",
    "connections:use",
    "runs:view",
}


def test_the_catalog_is_exactly_the_agreed_permissions():
    assert set(ALL_PERMISSIONS) == CATALOG


def test_an_admin_holds_every_permission():
    assert ROLE_PERMISSIONS[UserRole.ADMIN] == frozenset(CATALOG)


def test_a_member_holds_exactly_the_agreed_set():
    assert ROLE_PERMISSIONS[UserRole.MEMBER] == frozenset(MEMBER)


def test_a_member_cannot_delete_manage_users_or_read_the_audit_log():
    held = ROLE_PERMISSIONS[UserRole.MEMBER]
    assert not held & {
        "pipelines:delete",
        "connections:create",
        "connections:update",
        "connections:delete",
        "connections:test",
        "audit:view",
        "alerts:view",
        "alerts:create",
        "alerts:update",
        "alerts:delete",
        "users:view",
        "users:create",
        "users:update",
        "users:set_role",
        "users:delete",
        "roles:view",
        "roles:create",
        "roles:update",
        "roles:delete",
        "teams:view",
        "teams:create",
        "teams:update",
        "teams:delete",
        "api_keys:view",
        "api_keys:create",
        "api_keys:revoke",
        "cloud_credentials:view",
        "cloud_credentials:create",
        "cloud_credentials:update",
        "cloud_credentials:delete",
        "secret_stores:view",
        "secret_stores:create",
        "secret_stores:update",
        "secret_stores:delete",
    }


def test_every_role_is_defined():
    assert set(ROLE_PERMISSIONS) == set(UserRole)


@pytest.mark.parametrize("role", list(UserRole))
def test_a_role_never_grants_an_action_without_what_it_needs(role):
    # Holding delete without view is a role that can delete what it cannot see.
    assert missing_implied(ROLE_PERMISSIONS[role]) == {}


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


def test_creating_a_job_needs_to_use_a_connection_and_see_jobs():
    assert IMPLIES["jobs:create"] >= {"jobs:view", "connections:use"}


def test_using_a_connection_needs_to_see_it():
    assert "connections:view" in IMPLIES["connections:use"]


def test_operating_a_pipeline_needs_to_see_its_runs():
    assert "runs:view" in IMPLIES["pipelines:view"]


# The SPA's tests build a signed-in user from web/src/auth/permissions.contract.json, so the
# roles they exercise are the roles the server enforces. Regenerate after an intended change:
#   FERRYMAN_UPDATE_CONTRACT=1 uv run pytest tests/test_permissions.py
_CONTRACT = Path(__file__).resolve().parents[2] / "web/src/auth/permissions.contract.json"


def test_the_web_contract_matches_the_roles():
    live = {
        "all": sorted(ALL_PERMISSIONS),
        "roles": {role.value: sorted(ROLE_PERMISSIONS[role]) for role in UserRole},
    }
    if os.environ.get("FERRYMAN_UPDATE_CONTRACT"):
        _CONTRACT.write_text(json.dumps(live, indent=2) + "\n")
    assert json.loads(_CONTRACT.read_text()) == live, (
        f"{_CONTRACT.name} is out of date with permissions.py; regenerate it (see the comment "
        "above) and make sure the web tests still pass"
    )


def test_every_permission_has_a_description_for_the_role_editor():
    from ferryman.permissions import DESCRIPTIONS

    assert set(DESCRIPTIONS) == set(ALL_PERMISSIONS)
    assert all(text.strip() for text in DESCRIPTIONS.values())


def test_the_user_and_role_permissions_are_split_like_the_pipeline_ones():
    assert IMPLIES["users:create"] >= {"users:view", "roles:view"}
    assert IMPLIES["users:set_role"] >= {"users:view", "roles:view"}
    assert IMPLIES["users:update"] == {"users:view"}
    assert IMPLIES["users:delete"] == {"users:view"}
    for action in ("create", "update", "delete"):
        assert IMPLIES[f"roles:{action}"] == {"roles:view"}


def test_the_old_lumped_permission_is_gone():
    assert "users:manage" not in ALL_PERMISSIONS


def test_a_custom_role_is_checked_for_what_it_needs():
    from ferryman.permissions import check_permission_set

    assert check_permission_set({"pipelines:view", "runs:view"}) == []
    problems = check_permission_set({"pipelines:delete", "bogus:thing"})
    assert any("bogus:thing" in p for p in problems)
    assert any("pipelines:delete" in p and "pipelines:view" in p for p in problems)


def test_a_key_can_never_be_given_who_signs_in_what_a_role_allows_other_keys_or_the_organization():
    assert ALL_PERMISSIONS - KEY_GRANTABLE == {
        "jobs:sql",
        "users:view",
        "users:create",
        "users:update",
        "users:set_role",
        "users:delete",
        "roles:view",
        "roles:create",
        "roles:update",
        "roles:delete",
        "teams:view",
        "teams:create",
        "teams:update",
        "teams:delete",
        "api_keys:view",
        "api_keys:create",
        "api_keys:revoke",
        "organization:update",
        "cloud_credentials:view",
        "cloud_credentials:create",
        "cloud_credentials:update",
        "cloud_credentials:delete",
        "secret_stores:view",
        "secret_stores:create",
        "secret_stores:update",
        "secret_stores:delete",
    }


def test_what_a_key_may_hold_is_closed_under_implies():
    assert missing_implied(KEY_GRANTABLE) == {}
