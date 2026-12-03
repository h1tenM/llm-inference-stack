"""Passwords and login sessions.

- Passwords are hashed with scrypt (Python standard library) and a random salt.
- A login creates a random session token stored in Redis as session:{token} -> username.
  The browser keeps the token in an HttpOnly cookie.
"""

import hashlib
import hmac
import re
import secrets

from shared import schema

SESSION_COOKIE = "session"
USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,32}$")
MIN_PASSWORD_LEN = 8


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    _, salt_hex, digest_hex = stored.split("$")
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
    return hmac.compare_digest(digest.hex(), digest_hex)


async def create_session(r, username: str) -> str:
    token = secrets.token_urlsafe(32)
    await r.set(schema.session_key(token), username, ex=schema.SESSION_TTL_S)
    return token


async def get_session_user(r, token: str | None) -> str | None:
    if not token:
        return None
    return await r.get(schema.session_key(token))


async def delete_session(r, token: str | None) -> None:
    if token:
        await r.delete(schema.session_key(token))
