from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError


COOKIE_NAME = "testfusion_session"
API_PREFIX = "/api/v1"
hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return hasher.hash(password)


@lru_cache(maxsize=1)
def dummy_password_hash() -> str:
    return hash_password(token_urlsafe(32))


def verify_password(password: str, stored_hash: str | None) -> bool:
    try:
        verified = hasher.verify(stored_hash or dummy_password_hash(), password)
    except (VerificationError, InvalidHashError):
        return False
    return stored_hash is not None and verified


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def session_digest(token: str) -> str:
    return digest(f"session:{token}")


def csrf_token(token: str) -> str:
    return digest(f"csrf:{token}")


def verify_csrf(token: str, supplied_token: str) -> bool:
    return supplied_token.isascii() and compare_digest(csrf_token(token), supplied_token)
