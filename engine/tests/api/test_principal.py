import uuid

from sqlalchemy.orm import Session

from dataroute.api.principal import API_KEY, USER, Principal, of_user
from dataroute.db.models.user import User
from dataroute.enums import UserRole
from dataroute.permissions import permissions_for


def test_a_user_principal_carries_the_role_s_permissions_and_the_user(api_engine, member):
    with Session(api_engine) as s:
        user = s.get(User, member.id)
        actor = of_user(s, user)
    assert (actor.kind, actor.id, actor.tenant_id, actor.name) == (USER, member.id, member.tenant_id, member.email)
    assert actor.permissions == permissions_for(UserRole.MEMBER)
    assert actor.user is user


def test_a_message_names_a_person_by_email_and_a_key_as_a_key():
    key = Principal(kind=API_KEY, id=uuid.uuid4(), tenant_id=uuid.uuid4(), name="ci", permissions=frozenset())
    person = Principal(kind=USER, id=uuid.uuid4(), tenant_id=uuid.uuid4(), name="a@b.com", permissions=frozenset())
    assert (key.label, person.label) == ("API key ci", "a@b.com")
