"""Take the database's words out of job runs that a SQL step ended

A job run that failed on a SQL step kept the database's message in its own error_message, which
anyone who may view jobs reads, and such a message can quote a row. New ones only name the step
(jobs._sql_step); this rewrites the ones already stored the same way, each
SQL step's sentence in a message that several steps side by side wrote together. The message stays on the
step's attempt, which is returned only to someone who may use its connection.

Revision ID: 0050
Revises: 0049
Create Date: 2026-11-29
"""

import json
import re

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None

_ENDED = re.compile(r" (failed after \d+ attempts?|stopped on an error that a retry would repeat): ")


def _parts(steps: list, message: str) -> list[tuple[dict, str, str]]:
    # A job run's message is one sentence for each step that ended it, in the steps' order, each
    # opening with the step's number and name: steps side by side can end it together.
    starts = []
    at = 0
    for index, step in enumerate(steps):
        header = f"Step {index + 1} ({step.get('pipeline_name') or step.get('name') or ''})"
        found = message.find(header, at)
        while found > 0 and message[found - 1] != " ":
            found = message.find(header, found + 1)
        if found >= 0:
            starts.append((found, step, header))
            at = found + len(header)
    ends = [start for start, _, _ in starts[1:]] + [len(message)]
    return [(step, header, message[start:end]) for (start, step, header), end in zip(starts, ends)]


def _safe(steps: list, message: str) -> str:
    out = []
    for step, header, text in _parts(steps, message):
        ended = _ENDED.match(text, len(header)) if step.get("kind") == "SQL" else None
        out.append(f"{header} {ended.group(1)}. Its error is on the step." if ended else text.strip())
    return " ".join(out) if out else message


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, steps, error_message FROM job_runs WHERE status = 'FAILED' AND error_message IS NOT NULL")
    ).fetchall()
    for run_id, steps, message in rows:
        safe = _safe(steps if isinstance(steps, list) else json.loads(steps), message)
        if safe != message:
            bind.execute(
                sa.text("UPDATE job_runs SET error_message = :message WHERE id = :id"),
                {"message": safe, "id": run_id},
            )


def downgrade() -> None:
    # The words taken out are not kept anywhere but on the attempts.
    pass
