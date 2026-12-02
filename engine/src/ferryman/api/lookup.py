from fastapi import HTTPException


def get_in_tenant(session, model, row_id, tenant_id, what: str, *, lock: bool = False, afresh: bool | None = None):
    # A row by its id, for its own tenant alone: another tenant's reads as missing, in the same
    # words. lock: under its row lock. afresh: read past the session's copy, as a locked read is
    # unless told otherwise.
    row = session.get(model, row_id, with_for_update=lock, populate_existing=lock if afresh is None else afresh)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return row
