import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dataroute.db.base import Base


class PipelineSlot(Base):
    # Every pipeline this deployment has made, kept after the pipeline is deleted: a replication
    # slot is this deployment's to drop only when it is named for one of these (#125). Slot names
    # carry only the pipeline id, and another deployment reading the same source database names
    # its slots the same way. No foreign key, since it outlives the pipeline, and no tenant: slots
    # live per source database, which tenants share.
    __tablename__ = "pipeline_slots"

    pipeline_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True)
