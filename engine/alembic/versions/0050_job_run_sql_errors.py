"""Take the database's words out of job runs that a SQL step ended

A job run that failed on a SQL step kept the database's message in its own error_message, which
anyone who may view jobs reads, and such a message can quote a row. New ones only name the step
(jobs._sql_step); this rewrites the ones already stored the same way. The message stays on the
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

_KEPT = re.compile(
    r"(Step (\d+) \(.*?\) (?:failed after \d+ attempts?|stopped on an error that a retry would repeat)): ",
    re.DOTALL,
)


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, steps, error_message FROM job_runs WHERE status = 'FAILED' AND error_message IS NOT NULL")
    ).fetchall()
    for run_id, steps, message in rows:
        found = _KEPT.match(message)
        if found is None:
            continue
        steps = steps if isinstance(steps, list) else json.loads(steps)
        index = int(found.group(2)) - 1
        if index < len(steps) and steps[index].get("kind") == "SQL":
            bind.execute(
                sa.text("UPDATE job_runs SET error_message = :message WHERE id = :id"),
                {"message": f"{found.group(1)}. Its error is on the step.", "id": run_id},
            )


def downgrade() -> None:
    # The words taken out are not kept anywhere but on the attempts.
    pass
