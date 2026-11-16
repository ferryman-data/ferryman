import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

import ferryman.db.models.alert  # noqa: F401
import ferryman.db.models.api_key  # noqa: F401
import ferryman.db.models.audit  # noqa: F401
import ferryman.db.models.cloud_credential  # noqa: F401
import ferryman.db.models.connection  # noqa: F401
import ferryman.db.models.pipeline  # noqa: F401
import ferryman.db.models.pipeline_run  # noqa: F401
import ferryman.db.models.pipeline_slot  # noqa: F401
import ferryman.db.models.role  # noqa: F401
import ferryman.db.models.run_claim  # noqa: F401
import ferryman.db.models.secret  # noqa: F401

# Import all models so Alembic sees them
import ferryman.db.models.tenant  # noqa: F401
import ferryman.db.models.user  # noqa: F401
from ferryman.config import refuse_old_names
from ferryman.db.base import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    refuse_old_names()
    url = os.environ.get("FERRYMAN_DB_URL") or config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    refuse_old_names()
    db_url = os.environ.get("FERRYMAN_DB_URL")
    if db_url:
        config.set_main_option("sqlalchemy.url", db_url)
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
