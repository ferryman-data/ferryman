"""Store every user's email trimmed and lowercase

Sign-in compared emails exactly, so a user created as Bob@Example.com couldn't sign in as
bob@example.com, and the two could be separate accounts. The API now trims and lowercases every
email it stores or looks up; this does the same to the emails already stored. Two that differ only
in case or spaces would become one email, which users.email can't hold twice: the upgrade stops
and names them, to be resolved by hand.

Revision ID: 0031
Revises: 0030
Create Date: 2026-10-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


# As sign-in's str.strip(): every surrounding whitespace character, where trim() takes only spaces.
_NORMALIZED = r"lower(regexp_replace(email, '^\s+|\s+$', '', 'g'))"


def upgrade() -> None:
    conn = op.get_bind()
    clashes = (
        conn.execute(sa.text(f"SELECT {_NORMALIZED} FROM users GROUP BY {_NORMALIZED} HAVING count(*) > 1 ORDER BY 1"))
        .scalars()
        .all()
    )
    if clashes:
        raise RuntimeError(
            "These emails belong to more than one user, differing only in case or spaces: "
            f"{', '.join(clashes)}. Delete or rename all but one user of each, then upgrade again."
        )
    conn.execute(sa.text(f"UPDATE users SET email = {_NORMALIZED} WHERE email <> {_NORMALIZED}"))


def downgrade() -> None:
    # The case each email was typed in isn't kept, and lowercase emails work before this too.
    pass
