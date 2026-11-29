"""Take the database's words out of job runs that a SQL step ended

A job run that failed on a SQL step kept the database's message in its own error_message, which
anyone who may view jobs reads, and such a message can quote a row. New ones only name the step
(jobs._sql_step); this rewrites the ones already stored the same way, keeping
nothing else of a message that several steps side by side wrote together. The message stays on the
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


def _safe(steps: list, message: str) -> str:
    # Only words made here from the run's own steps: the database's can hold anything, another
    # step's opening among it, so nothing of a message a SQL step's failure is in is kept. What
    # another step beside it said goes too; its attempts still say it.
    out = []
    for index, step in enumerate(steps):
        if step.get("kind") != "SQL":
            continue
        header = f"Step {index + 1} ({step.get('name') or ''})"
        at = message.find(header)
        while at >= 0:
            ended = _ENDED.match(message, at + len(header))
            if ended and (at == 0 or message[at - 1] == " "):
                out.append(f"{header} {ended.group(1)}. Its error is on the step.")
                break
            at = message.find(header, at + 1)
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
