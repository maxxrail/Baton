"""Password hashing with argon2id (argon2-cffi's defaults, which follow RFC 9106)."""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD_CHARS = 12
_hasher = PasswordHasher()
# Verified against when the username doesn't exist, so a wrong username takes as long as a
# wrong password and response times don't reveal which usernames exist.
_DUMMY_HASH = _hasher.hash("baton-dummy-password-for-timing")


class WeakPasswordError(ValueError):
    pass


def check_strength(password: str) -> None:
    if len(password) < MIN_PASSWORD_CHARS:
        raise WeakPasswordError(f"passwords need at least {MIN_PASSWORD_CHARS} characters")
    if len(password) > 256:
        raise WeakPasswordError("passwords can be at most 256 characters")


def hash_password(password: str) -> str:
    check_strength(password)
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant work whether or not the user exists (`stored_hash=None`)."""
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    """True when the hash was made with weaker parameters than today's defaults."""
    return _hasher.check_needs_rehash(stored_hash)
