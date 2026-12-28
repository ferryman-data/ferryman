import argparse
import logging
import sys
import uuid
from dataclasses import dataclass, field

import sqlalchemy as sa
from cryptography.fernet import InvalidToken, MultiFernet

from ferryman.config import Settings
from ferryman.db.models.secret import Secret
from ferryman.db.session import build_engine, build_session_factory
from ferryman.logs import configure_logging
from ferryman.secrets import secret_keys

log = logging.getLogger(__name__)

BATCH = 500


@dataclass
class RotationReport:
    rotated: int = 0
    current: int = 0
    # Rows still under an older key: with --check, everything found there; after a rotation,
    # rows changed by someone else between the read and the write (run it again).
    remaining: int = 0
    unreadable: list[tuple[uuid.UUID, uuid.UUID, str]] = field(default_factory=list)

    @property
    def done(self) -> bool:
        return self.remaining == 0 and not self.unreadable


def rotate_secrets(session_factory, secret_key: str, *, write: bool = True, batch: int = BATCH) -> RotationReport:
    keys = secret_keys(secret_key)
    primary, every = keys[0], MultiFernet(keys)
    report = RotationReport()
    last_id = None
    while True:
        with session_factory() as session:
            query = sa.select(Secret.id, Secret.tenant_id, Secret.name, Secret.ciphertext)
            query = query.order_by(Secret.id)
            if last_id is not None:
                query = query.where(Secret.id > last_id)
            rows = session.execute(query.limit(batch)).all()
            if not rows:
                return report
            for secret_id, tenant_id, name, ciphertext in rows:
                try:
                    primary.decrypt(ciphertext)
                    report.current += 1
                    continue
                except InvalidToken:
                    pass
                try:
                    plaintext = every.decrypt(ciphertext)
                except InvalidToken:
                    report.unreadable.append((secret_id, tenant_id, name))
                    continue
                if not write:
                    report.remaining += 1
                    continue
                # Guarded on the ciphertext read: a secret re-entered meanwhile (through the API,
                # under the first key) must not be overwritten with the old value.
                changed = session.execute(
                    sa.update(Secret)
                    .where(Secret.id == secret_id, Secret.ciphertext == ciphertext)
                    .values(ciphertext=primary.encrypt(plaintext))
                ).rowcount
                if changed == 1:
                    report.rotated += 1
                else:
                    report.remaining += 1
            session.commit()
            last_id = rows[-1][0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ferryman-rotate-secrets",
        description="Re-encrypt every stored secret under the first key in FERRYMAN_SECRET_KEY.",
    )
    parser.add_argument(
        "--check", action="store_true", help="count the secrets still under an older key, writing nothing"
    )
    args = parser.parse_args(argv)
    settings = Settings()
    configure_logging(settings.log_format)
    settings.warn_of_published_secrets()
    if not settings.secret_key:
        log.error("FERRYMAN_SECRET_KEY is not set")
        return 2
    session_factory = build_session_factory(build_engine(settings.db_url))
    report = rotate_secrets(session_factory, settings.secret_key, write=not args.check)
    for secret_id, tenant_id, name in report.unreadable:
        log.error(
            "Secret %s (%s, tenant %s) can't be decrypted with any key in FERRYMAN_SECRET_KEY",
            secret_id,
            name,
            tenant_id,
        )
    if args.check:
        log.info(
            "%d secrets under the first key, %d under an older key, %d unreadable",
            report.current,
            report.remaining,
            len(report.unreadable),
        )
    else:
        log.info(
            "%d secrets re-encrypted, %d already under the first key, %d changed during the run "
            "(run it again), %d unreadable",
            report.rotated,
            report.current,
            report.remaining,
            len(report.unreadable),
        )
    if report.done:
        log.info("Every secret is under the first key: the other keys can be removed")
    return 0 if report.done else 1


if __name__ == "__main__":
    sys.exit(main())
