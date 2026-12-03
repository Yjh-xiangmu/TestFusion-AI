from datetime import timedelta
from json import dumps, loads

from cryptography.fernet import InvalidToken
from pydantic import TypeAdapter, ValidationError

from .api import ApiError
from .api_lab_store import cipher
from .api_workspace_schemas import LiveExtraction
from .db import utc_now


LIFETIME = timedelta(minutes=30)


def store_live_values(owner_id: int, values: list[LiveExtraction]) -> bytes | None:
    if not values:
        return None
    payload = dumps({'owner_id': owner_id, 'values': [item.model_dump(mode='json') for item in values]},
                    ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(payload) > 40_000:
        return None
    try:
        return cipher().encrypt(payload)
    except ApiError:
        return None


def read_live_values(owner_id: int, content: bytes | None, created_at) -> list[LiveExtraction]:
    if content is None or created_at < utc_now() - LIFETIME:
        return []
    try:
        payload = loads(cipher().decrypt(content, ttl=int(LIFETIME.total_seconds())))
        if payload.get('owner_id') == owner_id:
            return TypeAdapter(list[LiveExtraction]).validate_python(payload['values'])
    except (ApiError, InvalidToken, ValidationError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return []
