"""Short-lived, revision-scoped cache of the committed Agent context projection."""

import json
import re
from datetime import datetime, timedelta, timezone as datetime_timezone
from functools import lru_cache

from django.core.signing import BadSignature, Signer
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django_redis import get_redis_connection
from redis import ConnectionPool, Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .mcp_results import validate_data


HISTORY_HOURS = 24
HISTORY_TURNS = 6
HISTORY_CHARS = 6000
MAX_TTL = timedelta(minutes=5)
EMPTY_TTL = timedelta(seconds=15)
VERSION = 1

_NAMESPACE = f'support-context:v{VERSION}'
_EPOCH = datetime(1970, 1, 1, tzinfo=datetime_timezone.utc)
_MILLISECOND = timedelta(milliseconds=1)
_SOCKET_TIMEOUT = 0.2
_MAX_WIRE_SIZE = 128 * 1024
_TURN_ID = re.compile(r'turn-[1-9][0-9]{0,19}')
_REQUIRED_FIELDS = ('turn_id', 'user_text', 'assistant_text', 'intent')
_OPTIONAL_TYPES = {
    'budget_scope_evidence': list,
    'dialogue_state': dict,
    'product_references': list,
    'recommendation_basis': dict,
    'recommendation_groups': list,
    'explained_categories': list,
    'recommendation_bundles': list,
    'primary_bundle_id': str,
    'selected_bundle_id': str,
}


@lru_cache(maxsize=4)
def _bounded_client(pool):
    options = dict(pool.connection_kwargs)
    options.update(socket_connect_timeout=_SOCKET_TIMEOUT, socket_timeout=_SOCKET_TIMEOUT,
                   retry=Retry(NoBackoff(), 0), retry_on_timeout=False, retry_on_error=[],
                   health_check_interval=0)
    dedicated_pool = ConnectionPool(connection_class=pool.connection_class,
                                    max_connections=pool.max_connections, **options)
    return Redis(connection_pool=dedicated_pool)


def connection():
    """Use the configured Redis target with a separate, fail-fast socket pool."""
    return _bounded_client(get_redis_connection('default').connection_pool)


def key(owner, conversation_id, revision):
    scope = f'{owner}:{conversation_id}:{revision}'
    return f'{_NAMESPACE}:{salted_hmac(_NAMESPACE, scope, algorithm="sha256").hexdigest()}'


def _check_history(history):
    if not isinstance(history, list) or len(history) > HISTORY_TURNS:
        raise ValueError('Invalid context cache history')
    validate_data('get_conversation_context', {'history': history})
    turn_ids = set()
    for row in history:
        if not all(isinstance(row.get(field), str) for field in _REQUIRED_FIELDS):
            raise ValueError('Invalid context cache turn')
        turn_id = row['turn_id']
        if not _TURN_ID.fullmatch(turn_id) or turn_id in turn_ids:
            raise ValueError('Invalid context cache turn identity')
        turn_ids.add(turn_id)
        if any(field in row and not isinstance(row[field], expected)
               for field, expected in _OPTIONAL_TYPES.items()):
            raise ValueError('Invalid context cache annotation')
    if len(json.dumps(history, ensure_ascii=False)) > HISTORY_CHARS:
        raise ValueError('Context cache history exceeds its character budget')


def read(owner, conversation_id, revision, now):
    """Read and validate a signed cache entry without extending its lifetime."""
    try:
        raw = connection().get(key(owner, conversation_id, revision))
    except Exception:
        # An unavailable optional cache should not fail the authoritative read.
        return None
    if not isinstance(raw, (bytes, str)) or not raw or len(raw) > _MAX_WIRE_SIZE:
        return None
    try:
        if isinstance(raw, bytes):
            raw = raw.decode('ascii')
        if raw.startswith('.'):
            return None  # Only bounded, uncompressed JSON belongs to this version.
        data = Signer(salt=_NAMESPACE).unsign_object(raw)
        if (not isinstance(data, dict)
                or data.keys() != {'version', 'owner', 'conversation', 'revision', 'expires_ms', 'history'}
                or type(data['version']) is not int or data['version'] != VERSION
                or type(data['owner']) is not int or data['owner'] != owner
                or data['conversation'] != str(conversation_id)
                or type(data['revision']) is not int or data['revision'] != revision
                or type(data['expires_ms']) is not int):
            return None
        expires_at = _EPOCH + data['expires_ms'] * _MILLISECOND
        if now >= expires_at:
            return None
        history = data['history']
        _check_history(history)
        return history, expires_at
    except (BadSignature, ValueError, TypeError, OverflowError, RecursionError):
        return None


def write(owner, conversation_id, revision, history, expires_at):
    """Publish a bounded snapshot with its existing absolute visibility limit."""
    try:
        _check_history(history)
        now = timezone.now()
        expires_at = min(expires_at, now + (MAX_TTL if history else EMPTY_TTL))
        expires_ms = (expires_at - _EPOCH) // _MILLISECOND
        if expires_ms <= (now - _EPOCH) // _MILLISECOND:
            return
        data = {'version': VERSION, 'owner': owner, 'conversation': str(conversation_id),
                'revision': revision, 'expires_ms': expires_ms, 'history': history}
        raw = Signer(salt=_NAMESPACE).sign_object(data)
        if len(raw) <= _MAX_WIRE_SIZE:
            connection().set(key(owner, conversation_id, revision), raw, pxat=expires_ms)
    except Exception:
        # Never log payload contents or let a failed cache fill mask PostgreSQL.
        return
