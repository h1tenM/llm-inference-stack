"""API keys: create, list, edit, delete, and look up.

A key looks like "sk-<random>". We show it to the user once, when it's created.
Redis stores only its SHA-256 hash (the key ID), plus a short preview for display.
Each key is tied to exactly one model.
"""

import hashlib
import secrets
import time

from shared import schema

MAX_NAME_LEN = 40


def key_id_for(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def create_key(r, user: str, name: str, model: str) -> str:
    """Create a key and return the full secret (the only time it's available)."""
    secret = "sk-" + secrets.token_urlsafe(24)
    key_id = key_id_for(secret)
    await r.hset(schema.apikey_key(key_id), mapping={
        "user": user,
        "name": name,
        "model": model,
        "preview": f"{secret[:7]}...{secret[-4:]}",
        "created_at": time.time(),
    })
    await r.sadd(schema.user_keys_key(user), key_id)
    return secret


async def list_keys(r, user: str) -> list[dict]:
    """The user's keys, newest first. Each dict has the stored fields plus "id"."""
    result = []
    for key_id in await r.smembers(schema.user_keys_key(user)):
        data = await r.hgetall(schema.apikey_key(key_id))
        if data:
            result.append({"id": key_id, **data})
    return sorted(result, key=lambda k: float(k["created_at"]), reverse=True)


async def count_keys(r, user: str) -> int:
    return await r.scard(schema.user_keys_key(user))


async def owns_key(r, user: str, key_id: str) -> bool:
    return await r.hget(schema.apikey_key(key_id), "user") == user


async def update_key(r, key_id: str, name: str, model: str) -> None:
    await r.hset(schema.apikey_key(key_id), mapping={"name": name, "model": model})


async def delete_key(r, user: str, key_id: str) -> None:
    await r.delete(schema.apikey_key(key_id))
    await r.srem(schema.user_keys_key(user), key_id)


async def lookup(r, secret: str) -> dict | None:
    """For the chat API: the key's user, name and model, or None if the key is unknown."""
    data = await r.hgetall(schema.apikey_key(key_id_for(secret)))
    return data or None
