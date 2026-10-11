from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_ph = PasswordHasher()


def hash_password(password: str) -> str:
    return _ph.hash(password)


# Verified against when the email is unknown, so a miss costs the same argon2 work as a
# wrong password and response time doesn't reveal which accounts exist.
DUMMY_HASH = _ph.hash("dataroute-no-such-user")


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False
