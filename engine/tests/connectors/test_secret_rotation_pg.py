import uuid

import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session, sessionmaker

from ferryman.db.base import Base
from ferryman.db.models.audit import AuditEvent  # noqa: F401
from ferryman.db.models.secret import Secret
from ferryman.db.models.tenant import Tenant
from ferryman.db.models.user import User  # noqa: F401
from ferryman.secret_rotation import rotate_secrets

OLD, NEW = Fernet.generate_key().decode(), Fernet.generate_key().decode()


def test_rotation_compares_and_rewrites_bytea_on_postgres(pg_config):
    # The guard compares the ciphertext the command read with the stored bytea; SQLite's blob
    # comparison proves nothing about psycopg2's bytes binding.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        t = Tenant(id=uuid.uuid4(), name="t")
        s.add(t)
        s.flush()
        old = [
            Secret(tenant_id=t.id, name=f"pw-{i}", ciphertext=Fernet(OLD).encrypt(f"v{i}".encode())) for i in range(5)
        ]
        s.add_all(old)
        s.commit()
        ids = [row.id for row in old]

    report = rotate_secrets(sessionmaker(engine), f"{NEW},{OLD}", batch=2)
    assert (report.rotated, report.remaining, report.done) == (5, 0, True)

    with Session(engine) as s:
        stored = {row.id: row.ciphertext for row in s.scalars(sa.select(Secret))}
        # A guard that never matched (bytes bound as text) would leave every row as it was.
        assert [Fernet(NEW).decrypt(stored[i]).decode() for i in ids] == [f"v{i}" for i in range(5)]
        stale = stored[ids[0]]
    with Session(engine) as s:
        assert (
            s.execute(
                sa.update(Secret)
                .where(Secret.id == ids[0], Secret.ciphertext == Fernet(OLD).encrypt(b"v0"))
                .values(ciphertext=stale)
            ).rowcount
            == 0
        )
    engine.dispose()
