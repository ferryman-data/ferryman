import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def get_in_tenant(
    db: Session, model, row_id, tenant_id: uuid.UUID, what: str, *, lock: bool = False, afresh: bool | None = None
):
    # A row by its id, for its own tenant alone: another tenant's reads as missing, in the same
    # words. lock: under its row lock. afresh: read past the session's copy, as a locked read is
    # unless told otherwise.
    row = db.get(model, row_id, with_for_update=lock, populate_existing=lock if afresh is None else afresh)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return row


@contextmanager
def conflict(db: Session, detail: str) -> Iterator[None]:
    # What the database's constraints refuse in the block is a 409 in these words, and nothing
    # of the request is kept. A unique index decides whether a name is taken, whatever a check
    # read before it, and any flush in the block, not only the commit, can be the first to meet it.
    try:
        yield
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=detail)
