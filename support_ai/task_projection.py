"""Public task summaries never disclose stored condition evidence or bindings."""
import re
import uuid

from django.conf import settings
from .pii import redact_value


def _task_summary(value):
    return {**{key: redact_value(value[key]) for key in ('title', 'revision', 'status')},
            'id': str(uuid.UUID(value['id']))}


def support_contract():
    return ('recommendation-tasks-v1' if getattr(settings, 'SUPPORT_TASK_STATE_ENABLED', False)
            else 'focused-query-v1')


def public_response(value):
    return _public_response(value, task_scope=False)


def redact_response_for_storage(value):
    """Keep internal state in storage, preserving only validated trace metadata."""
    result = redact_value(value)
    trace_id = value.get('trace_id') if isinstance(value, dict) else None
    if isinstance(trace_id, str) and re.fullmatch(r'[0-9a-f]{32}', trace_id):
        result['trace_id'] = trace_id
    return result


def _public_response(value, *, task_scope):
    if isinstance(value, list):
        return [_public_response(item, task_scope=task_scope) for item in value]
    if not isinstance(value, dict):
        return redact_value(value)
    snapshot = value.get('dialogue_state') or {}
    task_scope = task_scope or snapshot.get('version') == '2.0'
    result = {key: _public_response(item, task_scope=task_scope) for key, item in value.items()}
    for key in ('conversation_id', 'request_id'):
        if value.get(key):
            try:
                result[key] = str(uuid.UUID(str(value[key])))
            except ValueError:
                pass  # Legacy display records retain their ordinary redaction.
    trace_id = value.get('trace_id')
    if isinstance(trace_id, str) and re.fullmatch(r'[0-9a-f]{32}', trace_id):
        # Only the trace metadata field may retain this server-owned format;
        # the same characters in buyer-visible free text remain redacted.
        result['trace_id'] = trace_id
    if snapshot.get('version') == '2.0':
        result.pop('dialogue_state', None)
    if task_scope:
        # The same purchase contract also appears inside task_plan steps. Keep
        # public conditions and product facts, but never expose their internal
        # source chain through a nested copy of the intent.
        for key in ('product_intent', 'purchase_intent'):
            if isinstance(result.get(key), dict):
                result[key].pop('evidence', None)
    result.pop('task_update', None)
    if isinstance(value.get('task_summary'), dict):
        result['task_summary'] = _task_summary(value['task_summary'])
    if isinstance(value.get('task_directory'), list):
        result['task_directory'] = [_task_summary(row) for row in value['task_directory'][:5]]
    return result
