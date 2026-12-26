import re
import secrets
from hashlib import sha256
from hmac import digest

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

_password_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1, type=Type.ID)
_session_token_pattern = re.compile(r"[A-Za-z0-9_-]{43}")


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (InvalidHashError, VerificationError):
        return False


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def valid_session_token(token: str | None) -> bool:
    return token is not None and _session_token_pattern.fullmatch(token) is not None


def session_token_hash(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def csrf_for_session(token: str) -> str:
    return digest(token.encode("ascii"), b"codeatlas-csrf-v1", "sha256").hex()
