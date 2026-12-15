"""One explicit assistant-history cutover; never called by startup or requests.

The signed plan freezes the scope. PostgreSQL locks fence concurrent SQL during
deletion, but cannot drain Python/model work that has not submitted SQL yet. The
operator must stop and drain every assistant writer before applying the plan.
"""
import hashlib
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core import signing
from django.db import connections, transaction
from django.db.models.deletion import Collector
from django_redis import get_redis_connection

from tools.postgresql_identity import require_database_identity
from .models import SupportConversation, SupportTurn
from .order_page import key as page_key


PREFIX = 'support-order-page:'
PLAN_SCHEMA = 'support-history-reset-v1'
SIGNING_SALT = 'support-history-reset-v1'
LOCK_ID = 8462172941305
PROOF_FLAGS = (
    'assistant_ingress_closed',
    'all_write_producers_stopped_and_cannot_resume',
    'http_and_sse_background_drained',
    'mcp_requests_and_private_leases_drained',
    'started_card_actions_drained',
)
PROOF_SOURCES = ('ingress', 'writers', 'http_sse', 'mcp', 'card_actions')
DELETE_KEYS = """
for i,k in ipairs(KEYS) do
  local raw=redis.call('GET',k)
  if raw and redis.sha1hex(raw)~=ARGV[i] then return -1 end
end
local deleted=0
for _,k in ipairs(KEYS) do deleted=deleted+redis.call('DEL',k) end
return deleted
"""


class ResetRefused(RuntimeError):
    """Safe operator-facing reason, without transport errors or stored content."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def _age(timestamp):
    try:
        date = datetime.fromisoformat(timestamp)
        if date.tzinfo is None:
            raise ValueError
        return (datetime.now(timezone.utc) - date).total_seconds()
    except (TypeError, ValueError):
        raise ResetRefused('Invalid operator evidence timestamp') from None


def _signed(value):
    return {'data': value, 'signature': signing.Signer(salt=SIGNING_SALT).sign(fingerprint(value))}


def read_signed(path):
    try:
        envelope = json.loads(Path(path).read_text(encoding='utf-8'))
        value = envelope['data']
        actual = signing.Signer(salt=SIGNING_SALT).unsign(envelope['signature'])
        if actual != fingerprint(value):
            raise ValueError
        return value
    except (OSError, ValueError, TypeError, KeyError, signing.BadSignature):
        raise ResetRefused('Plan or progress signature is invalid or unreadable') from None


def write_signed(path, value, *, create=False):
    path = Path(path)
    if create:
        # Never overwrite a previous freeze/receipt with a fresh all-history plan.
        with path.open('x', encoding='utf-8') as stream:
            stream.write(canonical(_signed(value)))
            stream.flush()
            os.fsync(stream.fileno())
        return
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            stream.write(canonical(_signed(value)))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def redis_identity(client):
    """Bind the actual server process and logical DB, without logging its URL."""
    server = client.info('server')
    info = client.client_info()
    run_id = server.get('run_id', server.get(b'run_id'))
    actual_db = info.get('db', info.get(b'db'))
    if isinstance(run_id, bytes):
        run_id = run_id.decode('ascii')
    configured_db = client.connection_pool.connection_kwargs.get('db', 0)
    if isinstance(actual_db, bytes):
        actual_db = actual_db.decode('ascii')
    if isinstance(actual_db, str) and re.fullmatch(r'[0-9]+', actual_db):
        actual_db = int(actual_db)
    if (not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{40}', run_id)
            or type(actual_db) is not int or actual_db < 0
            or int(configured_db) != actual_db):
        raise ResetRefused('Default Redis server or logical DB identity is incomplete')
    return {'alias': 'default', 'run_id': run_id, 'db': actual_db}


def require_targets(expected_database, expected_system_identifier, expected_redis_run_id,
                    expected_redis_db, *, client=None):
    if getattr(settings, 'AI_STORAGE_DB_ALIAS', 'default') != 'default':
        raise ResetRefused('This cutover requires the unified default database')
    if (not isinstance(expected_redis_run_id, str)
            or not re.fullmatch(r'[0-9a-f]{40}', expected_redis_run_id)
            or type(expected_redis_db) is not int or expected_redis_db < 0):
        raise ResetRefused('Explicit default Redis run ID and logical DB are required')
    try:
        database, system_id = require_database_identity(
            connections['default'], expected_database, expected_system_identifier)
        client = client if client is not None else get_redis_connection('default')
        redis = redis_identity(client)
    except ResetRefused:
        raise
    except Exception:
        raise ResetRefused('Cannot verify the expected PostgreSQL/default Redis identity') from None
    if redis != {'alias': 'default', 'run_id': expected_redis_run_id, 'db': expected_redis_db}:
        raise ResetRefused('Default Redis identity differs from the expected target')
    return {'postgres': {'alias': 'default', 'database': database, 'system_identifier': system_id},
            'redis': redis}, client


def require_live_target(target, client):
    actual, _ = require_targets(target['postgres']['database'], target['postgres']['system_identifier'],
                                target['redis']['run_id'], target['redis']['db'], client=client)
    if actual != target:
        raise ResetRefused('The live cutover target changed')


def conversation_snapshot(ids=None):
    """Freeze UUIDs and immutable turn metadata; never read message/answer bodies."""
    conversations = SupportConversation.objects.using('default').order_by('pk')
    turns = SupportTurn.objects.using('default').order_by('conversation_id', 'sequence', 'pk')
    if ids is not None:
        conversations = conversations.filter(pk__in=ids)
        turns = turns.filter(conversation_id__in=ids)
    turn_groups = {}
    for row in turns.values_list('conversation_id', 'pk', 'user_id', 'request_id',
                                'request_hash', 'sequence', 'created_at').iterator():
        turn_groups.setdefault(str(row[0]), []).append([str(value) for value in row[1:]])
    result = []
    for row in conversations.values_list('pk', 'user_id', 'revision', 'active_order_id',
                                         'active_order_at', 'created_at', 'updated_at').iterator():
        identity = str(row[0])
        metadata = turn_groups.pop(identity, [])
        result.append({'id': identity, 'revision': row[2], 'turn_count': len(metadata),
                       'binding': fingerprint({'conversation': [str(value) for value in row],
                                               'turns': metadata})})
    if turn_groups:
        raise ResetRefused('Assistant turn ownership is inconsistent')
    return result


def redis_snapshot(client):
    result = {}
    for raw_key in client.scan_iter(match=PREFIX + '*', count=200):
        name = raw_key.decode('ascii') if isinstance(raw_key, bytes) else raw_key
        if not isinstance(name, str) or not re.fullmatch(PREFIX + r'[0-9a-f]{40}', name):
            raise ResetRefused('An unrecognized key exists under the assistant-owned prefix')
        raw = client.get(name)
        if raw is None:  # Natural expiry is safe; never extend an old mapping's TTL.
            continue
        raw = raw.encode() if isinstance(raw, str) else raw
        try:
            data = json.loads(raw)
            owner = data['owner']
            conversation = str(uuid.UUID(data['conversation']))
            if type(owner) is not int or owner < 1 or page_key(owner, conversation) != name:
                raise ValueError
            if (type(data['revision']) is not int or data['revision'] < 0
                    or not isinstance(data['ids'], list) or len(data['ids']) > 20
                    or any(not isinstance(value, str) or len(value) > 64 for value in data['ids'])):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ResetRefused('An assistant-prefix mapping has an invalid ownership binding') from None
        # Store only key names and hashes, including legacy/orphaned owned mappings.
        result[name] = {'key': name, 'sha256': hashlib.sha256(raw).hexdigest(),
                        'redis_sha1': hashlib.sha1(raw).hexdigest()}
    return [result[name] for name in sorted(result)]


def protected_counts():
    """Counts are evidence only: normal business may continue during cutover."""
    labels = {'ai_storage', 'support_ai', 'engagement', 'orders', 'users', 'sessions'}
    excluded = {SupportConversation, SupportTurn}
    return {model._meta.label: model.objects.using('default').count()
            for model in apps.get_models()
            if model._meta.app_label in labels and model not in excluded}


def preview(target, client, plan_path):
    require_live_target(target, client)
    with transaction.atomic(using='default'):
        with connections['default'].cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conversations = conversation_snapshot()
        protected = protected_counts()
        keys = redis_snapshot(client)
        if redis_snapshot(client) != keys:
            raise ResetRefused('Assistant mappings changed during preview; drain writers and preview again')
        require_live_target(target, client)
    plan = {'schema': PLAN_SCHEMA, 'plan_id': str(uuid.uuid4()), 'created_at': utc_now(),
            'target': target, 'conversations': conversations, 'redis_prefix': PREFIX, 'redis_keys': keys,
            'protected_counts_before': protected,
            'preserved_redis': ['all keys outside support-order-page:', 'all other Redis aliases'],
            'scope': 'SupportConversation and CASCADE SupportTurn; frozen owned order-page mappings'}
    write_signed(plan_path, plan, create=True)
    return plan


def confirmation(plan):
    return 'RESET-SUPPORT-HISTORY:' + plan['plan_id'] + ':' + fingerprint(plan)


def require_drain_proof(proof, plan):
    if (not isinstance(proof, dict) or proof.get('schema') != PLAN_SCHEMA
            or proof.get('plan_id') != plan['plan_id']
            or proof.get('plan_fingerprint') != fingerprint(plan)
            or proof.get('target') != plan['target']
            or any(proof.get(flag) is not True for flag in PROOF_FLAGS)):
        raise ResetRefused('Drain proof must bind this plan/target and attest every assistant writer is stopped/drained')
    age = _age(proof.get('verified_at'))
    if age < -30 or age > 3600:
        raise ResetRefused('Drain proof must be verified within the last hour')
    evidence = proof.get('evidence')
    if (not isinstance(evidence, dict) or set(evidence) != set(PROOF_SOURCES)
            or any(not isinstance(value, str) or not value.strip() for value in evidence.values())):
        raise ResetRefused('Drain proof needs actual ingress/writer/HTTP-SSE/MCP/card-action evidence references')
    # The command cannot independently establish that a Python/model chain is
    # stopped. This explicit external attestation cannot be replaced by a count.


def require_frozen_conversations(current, frozen, *, resume):
    expected = {item['id']: item for item in frozen}
    actual = {item['id']: item for item in current}
    if (not resume and set(actual) != set(expected)) or any(
            identity in expected and item != expected[identity] for identity, item in actual.items()):
        raise ResetRefused('Conversation set or committed turns changed after the frozen preview')
    if not resume and actual != expected:
        raise ResetRefused('Conversation freeze does not match the preview')


def require_frozen_keys(current, frozen, *, resume):
    expected = {item['key']: item for item in frozen}
    for item in current:
        if item['key'] not in expected:
            if not resume:
                raise ResetRefused('New assistant mappings appeared after the preview')
        elif item != expected[item['key']]:
            raise ResetRefused('A frozen assistant mapping was replaced after the preview')


@contextmanager
def cutover_lock():
    """Serialize this operator tool without taking locks on business tables."""
    connection = connections['default']
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [LOCK_ID])
        if cursor.fetchone() != (True,):
            raise ResetRefused('Another assistant-history cutover is running')
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s)', [LOCK_ID])


def _table_lock():
    connection = connections['default']
    names = [connection.ops.quote_name(model._meta.db_table)
             for model in (SupportConversation, SupportTurn)]
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '5s'")
        cursor.execute('LOCK TABLE ' + ', '.join(names) + ' IN ACCESS EXCLUSIVE MODE')


def _delete_frozen(ids):
    collector = Collector(using='default')
    collector.collect(SupportConversation.objects.using('default').filter(pk__in=ids))
    allowed = {SupportConversation, SupportTurn}
    refusal = 'Conversation CASCADE now touches a protected model; stop and review'
    if set(collector.data) - allowed:
        raise ResetRefused(refusal)
    for queryset in tuple(collector.fast_deletes):
        if queryset.model in allowed:
            continue
        if queryset.exists():
            raise ResetRefused(refusal)
        collector.fast_deletes.remove(queryset)
    for update, batches in list(collector.field_updates.items()):
        field, _ = update
        if field.model in allowed:
            continue
        # Django can register a lazy SET_NULL queryset even when it matches no rows.
        # Drop that update so the collector never writes to a protected table.
        if any(batch.exists() if hasattr(batch, 'exists') else bool(batch) for batch in batches):
            raise ResetRefused(refusal)
        del collector.field_updates[update]
    _, counts = collector.delete()
    return {'conversations': counts.get(SupportConversation._meta.label, 0),
            'turns': counts.get(SupportTurn._meta.label, 0)}


def apply(plan_path, target, client, proof, confirm):
    plan = read_signed(plan_path)
    if (plan.get('schema') != PLAN_SCHEMA or plan.get('target') != target
            or plan.get('redis_prefix') != PREFIX):
        raise ResetRefused('Plan schema or target does not match this cutover')
    if confirm != confirmation(plan):
        raise ResetRefused('Explicit confirmation must exactly match the preview token')
    require_drain_proof(proof, plan)
    state_path = Path(str(plan_path) + '.progress.json')
    with cutover_lock():
        require_live_target(target, client)
        state = read_signed(state_path) if state_path.exists() else None
        if state is not None and (state.get('plan_fingerprint') != fingerprint(plan)
                                  or state.get('plan_id') != plan['plan_id']):
            raise ResetRefused('Progress belongs to another frozen plan')
        if state is None and not 0 <= _age(plan['created_at']) <= 86400:
            raise ResetRefused('A new cutover needs a preview made within the last 24 hours')
        frozen_ids = [item['id'] for item in plan['conversations']]
        frozen_keys = {item['key'] for item in plan['redis_keys']}
        if state is not None and state.get('status') == 'complete':
            if SupportConversation.objects.using('default').filter(pk__in=frozen_ids).exists():
                raise ResetRefused('A completed plan has reappearing frozen IDs; do not reuse it')
            if any(item['key'] in frozen_keys for item in redis_snapshot(client)):
                raise ResetRefused('A completed plan has reappearing frozen mappings; do not reuse it')
            return state
        resume = state is not None
        with transaction.atomic(using='default'):
            _table_lock()
            current = conversation_snapshot(frozen_ids if resume else None)
            require_frozen_conversations(current, plan['conversations'], resume=resume)
            require_frozen_keys(redis_snapshot(client), plan['redis_keys'], resume=resume)
            if state is None:
                state = {'plan_id': plan['plan_id'], 'plan_fingerprint': fingerprint(plan),
                         'target': target, 'status': 'started', 'started_at': utc_now(),
                         'drain_proof_fingerprint': fingerprint(proof)}
                # Durable scope before the first destructive action permits safe
                # recovery if the process dies between DB commit and receipt.
                write_signed(state_path, state, create=True)
            deleted = _delete_frozen(frozen_ids)
        state.update(status='database_deleted', last_deleted=deleted)
        write_signed(state_path, state)
        require_live_target(target, client)
        if not resume and SupportConversation.objects.using('default').exists():
            raise ResetRefused('New assistant writes appeared during cutover; keep writers stopped and retain this plan')
        require_frozen_keys(redis_snapshot(client), plan['redis_keys'], resume=resume)
        keys = plan['redis_keys']
        if keys:
            deleted_keys = client.eval(DELETE_KEYS, len(keys),
                                       *[item['key'] for item in keys],
                                       *[item['redis_sha1'] for item in keys])
            if deleted_keys == -1:
                raise ResetRefused('A frozen mapping changed; database cleanup committed, retain the same plan and drain again')
        else:
            deleted_keys = 0
        if SupportConversation.objects.using('default').filter(pk__in=frozen_ids).exists():
            raise ResetRefused('Frozen conversations reappeared; keep assistant writers stopped')
        if not resume and SupportConversation.objects.using('default').exists():
            raise ResetRefused('New assistant writes appeared during cutover; keep writers stopped and retain this plan')
        remaining = redis_snapshot(client)
        if any(item['key'] in frozen_keys for item in remaining):
            raise ResetRefused('Frozen mappings remain; retain this plan and keep assistant writers stopped')
        if remaining and not resume:
            raise ResetRefused('New assistant mappings appeared during cutover; keep writers stopped and retain this plan')
        state.update(status='complete', completed_at=utc_now(),
                     frozen_conversations=len(frozen_ids),
                     frozen_turns=sum(item['turn_count'] for item in plan['conversations']),
                     deleted_keys_this_attempt=deleted_keys, frozen_redis_keys=len(keys),
                     remaining_prefix_keys=len(remaining), protected_counts_after=protected_counts())
        write_signed(state_path, state)
        return state
