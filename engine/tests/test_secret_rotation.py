import uuid
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.orm import Session, sessionmaker

from ferryman import secret_rotation
from ferryman.api.app import create_app
from ferryman.db.base import Base
from ferryman.db.models.secret import Secret
from ferryman.db.models.tenant import Tenant
from ferryman.secret_rotation import RotationReport, main, rotate_secrets
from ferryman.secrets import DbSecretResolver, UndecryptableSecretError, build_fernet, secret_keys

OLD, NEW, LOST = (Fernet.generate_key().decode() for _ in range(3))


def _store(session, tenant_id, key, value, name="password") -> Secret:
    secret = Secret(tenant_id=tenant_id, name=name, ciphertext=Fernet(key).encrypt(value.encode()))
    session.add(secret)
    session.commit()
    return secret


def _ciphertext(session, secret_id) -> bytes:
    session.expire_all()
    return session.get(Secret, secret_id).ciphertext


def _factory(db_engine):
    return sessionmaker(db_engine)


# --- the key list ---


def test_the_first_key_encrypts_and_every_key_decrypts():
    fernet = build_fernet(f"{NEW},{OLD}")
    token = fernet.encrypt(b"pw")
    assert Fernet(NEW).decrypt(token) == b"pw"
    with pytest.raises(InvalidToken):
        Fernet(OLD).decrypt(token)
    assert fernet.decrypt(Fernet(OLD).encrypt(b"old")) == b"old"


def test_one_key_still_means_what_it_did():
    token = build_fernet(NEW).encrypt(b"pw")
    assert Fernet(NEW).decrypt(token) == b"pw"


def test_spaces_around_the_keys_are_ignored():
    assert len(secret_keys(f" {NEW} , {OLD} ")) == 2


def test_no_key_is_no_fernet():
    assert build_fernet(None) is None
    assert build_fernet("") is None


@pytest.mark.parametrize("value, position", [("not-a-key", "1 of 1"), (f"{NEW},nope", "2 of 2"), (f"{NEW},", "2 of 2")])
def test_a_bad_key_is_named_by_its_position_never_by_its_value(value, position):
    with pytest.raises(ValueError) as exc:
        build_fernet(value)
    message = str(exc.value)
    assert position in message
    assert "nope" not in message and "not-a-key" not in message and NEW not in message
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_a_secret_written_under_an_older_key_still_resolves(session, tenant):
    secret = _store(session, tenant.id, OLD, "s3cret")
    assert DbSecretResolver(session, build_fernet(f"{NEW},{OLD}")).resolve(secret.id.hex, tenant.id) == "s3cret"
    with pytest.raises(UndecryptableSecretError, match="any key in FERRYMAN_SECRET_KEY"):
        DbSecretResolver(session, build_fernet(NEW)).resolve(secret.id.hex, tenant.id)


def test_the_api_encrypts_with_the_first_key(db_engine):
    app = create_app(engine=db_engine, session_secret="test-secret", secret_key=f"{NEW},{OLD}")
    assert Fernet(NEW).decrypt(app.state.fernet.encrypt(b"pw")) == b"pw"


def test_the_api_refuses_to_start_with_a_bad_key(db_engine):
    with pytest.raises(ValueError, match="key 2 of 2"):
        create_app(engine=db_engine, session_secret="test-secret", secret_key=f"{NEW},nope")


# --- rotation ---


def test_rotation_re_encrypts_older_rows_and_leaves_current_ones_alone(db_engine, session, tenant):
    old = _store(session, tenant.id, OLD, "from-old")
    current = _store(session, tenant.id, NEW, "from-new")
    current_before = _ciphertext(session, current.id)

    report = rotate_secrets(_factory(db_engine), f"{NEW},{OLD}")

    assert (report.rotated, report.current, report.remaining, report.unreadable) == (1, 1, 0, [])
    assert report.done
    assert Fernet(NEW).decrypt(_ciphertext(session, old.id)) == b"from-old"
    assert _ciphertext(session, current.id) == current_before


def test_rotation_works_through_every_batch(db_engine, session, tenant):
    ids = [_store(session, tenant.id, OLD, f"pw-{i}").id for i in range(7)]
    report = rotate_secrets(_factory(db_engine), f"{NEW},{OLD}", batch=3)
    assert report.rotated == 7
    assert [Fernet(NEW).decrypt(_ciphertext(session, i)).decode() for i in ids] == [f"pw-{i}" for i in range(7)]


def test_a_second_rotation_changes_nothing(db_engine, session, tenant):
    _store(session, tenant.id, OLD, "pw")
    rotate_secrets(_factory(db_engine), f"{NEW},{OLD}")
    again = rotate_secrets(_factory(db_engine), f"{NEW},{OLD}")
    assert (again.rotated, again.current, again.done) == (0, 1, True)


def test_check_counts_without_writing(db_engine, session, tenant):
    old = _store(session, tenant.id, OLD, "pw")
    before = _ciphertext(session, old.id)
    report = rotate_secrets(_factory(db_engine), f"{NEW},{OLD}", write=False)
    assert (report.rotated, report.remaining, report.done) == (0, 1, False)
    assert _ciphertext(session, old.id) == before


def test_a_row_no_key_reads_is_reported_and_left_as_it_is(db_engine, session, tenant):
    lost = _store(session, tenant.id, LOST, "gone", name="alert:ops")
    before = _ciphertext(session, lost.id)
    report = rotate_secrets(_factory(db_engine), f"{NEW},{OLD}")
    assert report.unreadable == [(lost.id, tenant.id, "alert:ops")]
    assert not report.done
    assert _ciphertext(session, lost.id) == before


def test_a_secret_re_entered_during_the_rotation_keeps_its_new_value(db_engine, session, tenant, monkeypatch):
    secret = _store(session, tenant.id, OLD, "old-password")

    # cryptography 51's MultiFernet can't be subclassed.
    class ReEnteredMidRun:
        def __init__(self, keys):
            self._every = MultiFernet(keys)

        def decrypt(self, token):
            plaintext = self._every.decrypt(token)
            # The API stores a new password between the command's read and its write.
            with Session(db_engine) as other:
                other.execute(
                    sa.update(Secret)
                    .where(Secret.id == secret.id)
                    .values(ciphertext=Fernet(NEW).encrypt(b"new-password"))
                )
                other.commit()
            return plaintext

    monkeypatch.setattr(secret_rotation, "MultiFernet", ReEnteredMidRun)
    report = rotate_secrets(_factory(db_engine), f"{NEW},{OLD}")

    assert (report.rotated, report.remaining, report.done) == (0, 1, False)
    assert Fernet(NEW).decrypt(_ciphertext(session, secret.id)) == b"new-password"


# --- the command ---


@pytest.fixture
def file_db(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'cp.db'}"
    engine = sa.create_engine(url)
    Base.metadata.create_all(engine)
    monkeypatch.setenv("FERRYMAN_DB_URL", url)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name="t")
        s.add(tenant)
        s.commit()
        yield s, tenant.id
    engine.dispose()


def test_the_command_rotates_then_reports_done(file_db, monkeypatch):
    s, tenant_id = file_db
    _store(s, tenant_id, OLD, "pw")
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", f"{NEW},{OLD}")
    log = MagicMock()
    monkeypatch.setattr(secret_rotation, "log", log)

    assert main(["--check"]) == 1
    assert main([]) == 0
    assert main(["--check"]) == 0
    messages = [c.args[0] % c.args[1:] for c in log.info.call_args_list]
    assert "0 secrets under the first key, 1 under an older key, 0 unreadable" in messages
    assert (
        "1 secrets re-encrypted, 0 already under the first key, 0 changed during the run (run it again), 0 unreadable"
        in messages
    )
    assert "Every secret is under the first key: the other keys can be removed" in messages


def test_the_command_names_an_unreadable_secret_and_fails(file_db, monkeypatch):
    s, tenant_id = file_db
    lost = _store(s, tenant_id, LOST, "gone", name="alert:ops")
    monkeypatch.setenv("FERRYMAN_SECRET_KEY", NEW)
    log = MagicMock()
    monkeypatch.setattr(secret_rotation, "log", log)

    assert main([]) == 1
    (call,) = log.error.call_args_list
    assert call.args[1:] == (lost.id, "alert:ops", tenant_id)
    assert "gone" not in str(log.mock_calls)


def test_the_command_needs_a_key(file_db, monkeypatch):
    monkeypatch.delenv("FERRYMAN_SECRET_KEY", raising=False)
    assert main([]) == 2


def test_the_report_is_done_only_with_nothing_left():
    assert RotationReport(rotated=3, current=2).done
    assert not RotationReport(remaining=1).done
    assert not RotationReport(unreadable=[(uuid.uuid4(), uuid.uuid4(), "x")]).done


def test_the_command_warns_of_published_secrets_as_every_other_process_does(file_db, monkeypatch):
    from ferryman.config import Settings

    monkeypatch.setenv("FERRYMAN_SECRET_KEY", NEW)
    warned = MagicMock()
    monkeypatch.setattr(Settings, "warn_of_published_secrets", warned)
    assert main([]) == 0
    warned.assert_called_once_with()
