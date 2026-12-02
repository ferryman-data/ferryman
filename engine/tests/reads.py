import dataclasses

from ferryman.connectors.base import ChangeRead, IncrementalRead, Read

_CHANGE = {f.name for f in dataclasses.fields(ChangeRead)}
_ALWAYS = {"cursor_column", "cursor_value", "inclusive"}


def read_of(state: dict | None) -> Read | None:
    # A read from the mapping a test spells it as, by its keys: a change read when it names a slot
    # or a checkpoint, else an INCREMENTAL one; None, a full read. A key that is no part of a read
    # is a TypeError, so a misspelled one never passes as a default.
    if state is None:
        return None
    if "slot" in state or "checkpoint" in state:
        return ChangeRead(**state)
    return IncrementalRead(**state)


def state_of(read: Read | None) -> dict | None:
    # The other way, for a fake source that keeps what the executor gave it: a part of a capped or
    # early-ended read left at its default is left out, so a test can say a read had no cap.
    if read is None:
        return None
    fields = dataclasses.asdict(read)
    if isinstance(read, ChangeRead):
        return fields
    always = _ALWAYS | ({"rewrites"} if read.parts else set())
    return {k: v for k, v in fields.items() if k in always or v not in (None, False)}
