import pytest

from ferryman.cli.client import Api
from ferryman.permissions import KEY_GRANTABLE
from tests.api.conftest import (  # noqa: F401
    api_engine,
    client,
    fernet_key,
    login,
    new_client,
    tenant,
    user,
)


@pytest.fixture
def api_as(client, new_client, user):  # noqa: F811
    # The command's client over the app itself, in this process, as an API key holding these
    # permissions (every one a key may hold, by default).
    def make(permissions=None, **key) -> Api:
        login(client, user)
        body = {"name": f"files-{len(made)}", "permissions": sorted(permissions or KEY_GRANTABLE), **key}
        created = client.post("/api-keys", json=body)
        assert created.status_code == 201, created.text
        made.append(created.json())
        return Api(new_client(csrf=False), created.json()["token"])

    made: list[dict] = []
    return make


@pytest.fixture
def api(api_as) -> Api:
    return api_as()
