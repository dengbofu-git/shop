"""Application-owned persistence and ownership checks, outside the Agent graph."""

from ai_storage.database import alias as ai_db_alias

import json
from datetime import timedelta

from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, DatabaseError, InterfaceError, connections, transaction
from django.utils import timezone

from users.models import UserProfile
from ai_storage.models import BuyerMemory

from . import context_cache
from .context_cache import HISTORY_CHARS, HISTORY_HOURS, HISTORY_TURNS
from .contracts import Preferences, RequiredConditions, QueryConditions
from .models import SupportConversation, SupportTask, SupportTurn
from .pii import redact
from .bundle_references import compact_bundle_references


HISTORY_WINDOW = timedelta(hours=HISTORY_HOURS)


def recommendation_basis(response):
    """Bounded server-saved selection filters, only for explaining past choices."""
    raw = response.get('recommendation_basis') or response.get('product_intent') or {}
    if not isinstance(raw, dict):
        return {}
    try:
        basis = {'required':RequiredConditions.model_validate(raw.get('required', {})).model_dump(),
                 'preferred':QueryConditions.model_validate(raw.get('preferred', {})).model_dump(),
                 'excluded':QueryConditions.model_validate(raw.get('excluded', {})).model_dump()}
    except ValueError:
        return {}
    return basis if any(value for part in basis.values() for value in part.values()) else {}


class ConversationConflict(Exception):
    pass


class PreferenceStorageUnavailable(DatabaseError):
    """A failed prerequisite read; never treat unavailable storage as no memory."""
    def __init__(self, configuration_error=False):
        super().__init__('Preference storage is unavailable')
        self.configuration_error = configuration_error


def _preference_connection_failure(exc):
    cause = exc.__cause__ or exc
    code = getattr(cause, 'pgcode', None) or ''
    text = str(cause).lower()
    configuration = code in ('28P01', '28000', '42P01', '42703', '3D000', '42501') or any(
        value in text for value in ('password authentication failed', 'does not exist', 'permission denied'))
    stale = code.startswith('08') or code in ('57P01', '57P02', '57P03') or any(
        value in text for value in ('server closed the connection', 'connection already closed',
            'connection not open', 'ssl connection has been closed', 'ssl syscall error: eof detected'))
    return stale and not configuration, configuration


def saved_preferences(user):
    for attempt in range(2):
        try:
            from ai_storage.profile_service import read_preferences
            record = read_preferences(user)
            if record is not None:
                record['preferences'] = Preferences.model_validate(record['preferences']).model_dump()
            return record
            break
        except (DatabaseError, InterfaceError) as exc:
            stale, configuration = _preference_connection_failure(exc)
            connection = connections[ai_db_alias()]
            # Retry only this read, once, on a known broken transport. Never
            # replay the workflow/commit, change request IDs, or retry writes.
            if attempt == 0 and stale and not connection.in_atomic_block:
                connection.close()
                continue
            raise PreferenceStorageUnavailable(configuration) from exc


def _require_history_revision(conversations, conversation, revision):
    if not conversations.filter(pk=conversation.pk, revision=revision).exists():
        raise ConversationConflict('会话已更新，请重新读取后再提交')


def _project_recent_turns(turns):
    # A row may cross the window while the database or projection is running.
    now = timezone.now()
    while True:
        turns = [turn for turn in turns if turn.created_at >= now - HISTORY_WINDOW]
        history = context_from_turns(turns)
        now = timezone.now()
        if not history:
            # A nonempty snapshot may exceed the character budget. Do not
            # memoize that distinction as a genuinely empty time window.
            if turns and turns[0].created_at < now - HISTORY_WINDOW:
                continue
            return history, None if turns else now + context_cache.EMPTY_TTL
        retained = turns[:len(history)]
        expires = min(turn.created_at for turn in retained) + HISTORY_WINDOW
        if expires >= now:
            return history, min(expires, now + context_cache.MAX_TTL)


def recent_context(conversation, *, expected_revision=None):
    """Read owned recent history; a request may pin its authorized revision."""
    if conversation is None:
        return []
    database = conversation._state.db or DEFAULT_DB_ALIAS
    conversations = SupportConversation.objects.using(database).filter(user_id=conversation.user_id)
    revision = expected_revision
    if revision is None:
        # Local callers historically read the latest even with an older
        # Django object; an MCP grant instead pins its authorized revision.
        revision = conversations.filter(pk=conversation.pk).values_list('revision', flat=True).first()
        if revision is None:
            raise ConversationConflict('咨询已删除，请开始新对话')
    scope = (conversation.user_id, conversation.pk, revision)
    connection = connections[database]
    use_cache = connection.get_autocommit() and not connection.in_atomic_block
    if use_cache:
        hit = context_cache.read(*scope, timezone.now())
        if hit is not None:
            history, expires = hit
            _require_history_revision(conversations, conversation, revision)
            if timezone.now() < expires:
                return history

    # The join binds the rows and expected revision to the same DB snapshot.
    # A concurrent commit can make this query empty, so recheck even on zero rows.
    turns = list(SupportTurn.objects.using(database).filter(
        conversation_id=conversation.pk, user_id=conversation.user_id,
        conversation__user_id=conversation.user_id, conversation__revision=revision,
        sequence__lte=revision, created_at__gte=timezone.now() - HISTORY_WINDOW,
    ).only('user_text', 'answer', 'intent', 'response', 'created_at').order_by('-sequence')[:HISTORY_TURNS])
    history, expires = _project_recent_turns(turns)
    _require_history_revision(conversations, conversation, revision)
    if use_cache and expires is not None and expires > timezone.now():
        context_cache.write(*scope, history, expires)
        if timezone.now() >= expires:
            history, _ = _project_recent_turns(turns)
    return history


def _recommendation_task_id(turn):
    """Owned committed result identity, for application binding rather than prompts."""
    if turn.response.get('compliance_blocked'):
        return None
    from .semantic_planning import DialogueState
    try:
        state = DialogueState.model_validate(turn.response.get('dialogue_state') or {})
    except ValueError:
        return None
    if state.version != '2.0' or state.task != 'recommendation' or state.task_id is None:
        return None
    if SupportTask.objects.filter(pk=state.task_id, conversation_id=turn.conversation_id,
                                  conversation__user_id=turn.user_id).exists():
        return state.task_id
    return None


def context_from_turns(turns):
    """Build bounded model context from committed turns, newest first."""
    result = []
    remaining = HISTORY_CHARS - 2  # JSON array brackets.
    for index, turn in enumerate(turns):
        if index >= HISTORY_TURNS:
            break
        # Only committed turns and redacted text enter the model; no raw business objects.
        text = redact(turn.user_text)
        answer = redact(turn.answer)[:1500]
        item = {'turn_id': 'turn-{}'.format(turn.pk), 'user_text': text,
                'assistant_text': answer, 'intent': turn.intent}
        domains = []
        if not turn.response.get('compliance_blocked'):
            order_result = turn.response.get('order_result') or {}
            if order_result.get('status') == 'success' and order_result.get('orders'):
                domains.append('orders')
            if (turn.response.get('recommendations') or turn.response.get('recommendation_bundles')
                    or turn.response.get('explained_products')):
                domains.append('products')
            if turn.response.get('knowledge_sources') or 'question_answering' in turn.response.get('intents', []):
                domains.append('knowledge')
            for action in turn.response.get('actions') or []:
                domain = {'buyer_orders': 'orders', 'buyer_products': 'products'}.get(action.get('target'))
                if domain and domain not in domains:
                    domains.append(domain)
        item['result_domains'] = domains
        # These annotations originate in a committed application result, not a
        # model-authored context list. Bind the interpretation to this exact turn.
        purchase = (turn.response.get('product_intent') or
                    (turn.response.get('dialogue_state') or {}).get('purchase') or {})
        scope_evidence = [{key: evidence[key] for key in ('field', 'value', 'quote', 'context_turn_id')}
            for evidence in purchase.get('evidence', [])
            if evidence.get('context_turn_id') and (evidence.get('source') == 'CURRENT' or
                (evidence.get('source') == 'CONTEXT' and evidence.get('source_id') == item['turn_id']))
            and evidence.get('field') == 'required.price_basis' and evidence.get('value') in ('unit', 'total')
            and evidence.get('quote') == text][:1]
        if scope_evidence:
            item['budget_scope_evidence'] = scope_evidence
        if index == 0 and turn.response.get('dialogue_state'):
            # Only application-committed JSON is admitted; clients cannot submit
            # state. Bind this turn's CURRENT evidence to its real persisted ID.
            from .semantic_planning import DialogueState
            try:
                snapshot = DialogueState.model_validate(turn.response['dialogue_state'])
                if snapshot.purchase:
                    for evidence in snapshot.purchase.evidence:
                        if evidence.source == 'CURRENT':
                            if evidence.quote not in text:
                                raise ValueError('Invalid saved evidence')
                            evidence.source = 'CONTEXT'
                            evidence.source_id = item['turn_id']
                if len(json.dumps(snapshot.model_dump(), ensure_ascii=False)) > 3000:
                    snapshot = DialogueState(status='pending', task=snapshot.task,
                                             missing_fields=['details'])
                item['dialogue_state'] = snapshot.model_dump()
            except ValueError:
                # An invalid latest snapshot is an explicit boundary; never
                # search older turns and revive a different pending task.
                item['dialogue_state'] = DialogueState().model_dump()
        # Preserve display order and names to resolve "the second product". Historical
        # prices/stock are deliberately excluded; names identify products, not facts.
        products = (turn.response.get('recommendations') or turn.response.get('recommendation_references')
                    or turn.response.get('explained_products') or [])[:12]
        if products:
            item['product_references'] = [
                {'position': i + 1, 'name': redact(str(p.get('name', '')))[:100],
                 'product_name': redact(str(p.get('product_name', '')))[:100]}
                for i, p in enumerate(products)
            ]
            for reference, product in zip(item['product_references'], products):
                # IDs originate only from application-owned tool results, never
                # from the resolver or user text. Historical price/stock stay out.
                if type(product.get('sku_id')) is int and product['sku_id'] > 0:
                    reference['sku_id'] = product['sku_id']
                if product.get('category'):
                    reference['category'] = redact(str(product['category']))[:40]
                if product.get('group_position'):
                    reference['group_position'] = product['group_position']
                    reference['group_category'] = redact(product.get('group_category', ''))[:40]
                if product.get('position_in_group'):
                    reference['position_in_group'] = product['position_in_group']
            basis = recommendation_basis(turn.response)
            if basis:
                item['recommendation_basis'] = basis
        if turn.response.get('recommendation_groups'):
            item['recommendation_groups'] = [
                {'position': group['position'], 'category': redact(group['category'])[:40]}
                for group in turn.response['recommendation_groups'][:6]
            ]
        if turn.response.get('explained_categories'):
            item['explained_categories'] = list(turn.response['explained_categories'][:6])
        bundle_refs = compact_bundle_references(turn.response)
        if bundle_refs:
            item['recommendation_bundles'] = bundle_refs
            item['primary_bundle_id'] = turn.response.get('primary_bundle_id') or bundle_refs[0]['bundle_id']
        if item.get('product_references') or bundle_refs:
            task_id = _recommendation_task_id(turn)
            if task_id:
                # This trusted marker is stripped by the model-context projection.
                item['recommendation_task_id'] = task_id
        size = len(json.dumps(item, ensure_ascii=False)) + (2 if result else 0)
        # A long grouped reply must not evict the entire newest turn. Prefer
        # product identity references over verbose historical assistant prose.
        if not result:
            while size > remaining and len(item['assistant_text']) > 240:
                item['assistant_text'] = item['assistant_text'][:-200]
                size = len(json.dumps(item, ensure_ascii=False))
            while size > remaining and item.get('product_references'):
                item['product_references'].pop()
                size = len(json.dumps(item, ensure_ascii=False))
            while size > remaining and item.get('recommendation_bundles'):
                item['recommendation_bundles'].pop()
                size = len(json.dumps(item, ensure_ascii=False))
        if not item.get('product_references') and not item.get('recommendation_bundles'):
            item.pop('recommendation_task_id', None)
            size = len(json.dumps(item, ensure_ascii=False)) + (2 if result else 0)
        if size > remaining:
            break
        remaining -= size
        result.append(item)
    return list(reversed(result))


def current_order_context(user, conversation, message):
    """Legacy adapter for old local callers; HTTP/preview use lazy order tools."""
    from .order_contracts import prepare_order_input, rule_order_query
    from .order_queries import OrderQueryContext
    from .mcp_client import AgentDataAccess
    from .configuration import effective_configuration
    safe, references = prepare_order_input(message)
    context = OrderQueryContext(owner_id=user.pk, references=references,
        conversation_id=getattr(conversation, 'pk', None),
        active_order_id=getattr(conversation, 'active_order_id', ''),
        active_order_at=getattr(conversation, 'active_order_at', None))
    with AgentDataAccess(config=effective_configuration(), message=safe, owner_id=user.pk,
                         conversation=conversation, references=references, order_context=context) as access:
        queried = access.call('get_order_status', query=rule_order_query(safe), request=safe)
    return safe, json.dumps(queried['data']['orders'], ensure_ascii=False), context.selected_order_id


def select_bundle_context(user, conversation, history, selection):
    """Apply a browser selection only to an owned, recent, saved result."""
    if conversation is None:
        return False
    turn = SupportTurn.objects.filter(user=user, conversation=conversation,
        request_id=selection['request_id'], created_at__gte=timezone.now() - timedelta(hours=HISTORY_HOURS)).first()
    if turn is None:
        return False
    item = next((row for row in history if row['turn_id'] == 'turn-{}'.format(turn.pk)), None)
    if item is None:
        return False
    bundle = next((b for b in item.get('recommendation_bundles', [])
                   if b['bundle_id'] == selection['bundle_id']), None)
    if bundle is None or not bundle.get('items'):
        return False
    item['selected_bundle_id'] = bundle['bundle_id']
    item['product_references'] = list(bundle['items'])
    return True


def replay(user, request_id, request_hash):
    turn = SupportTurn.objects.filter(user=user, request_id=request_id).first()
    if turn is None:
        return None
    if turn.request_hash != request_hash:
        raise ConversationConflict('相同请求 ID 不能用于不同内容')
    return turn.response


@transaction.atomic
def commit_turn(user, conversation, revision, request_id, request_hash, message, response, order_id=None,
                order_page=None, task_context=None, profile_source_at=None):
    from .streaming import checkpoint
    checkpoint()
    # Serialize only the short commit, including retries of a first/new conversation.
    UserProfile.objects.select_for_update().get(pk=user.pk)
    existing = replay(user, request_id, request_hash)
    if existing is not None:
        return existing
    if conversation is None:
        current = SupportConversation.objects.create(user=user)
    else:
        current = SupportConversation.objects.select_for_update().filter(pk=conversation.pk, user=user).first()
        if current is None:
            raise ConversationConflict('咨询已删除，请开始新对话')
        if current.revision != revision:
            raise ConversationConflict('会话已更新，请重新读取后再提交')
    current.revision += 1
    fields = ['revision', 'updated_at']
    if response.get('compliance_blocked'):
        order_id = order_page = None
    if order_id is not None:
        from .order_queries import binding_for_commit
        current.active_order_id = binding_for_commit(user.pk, order_id)
        current.active_order_at = timezone.now() if current.active_order_id else None
        fields += ['active_order_id', 'active_order_at']
    current.save(update_fields=fields)
    from .task_projection import redact_response_for_storage
    result = dict(redact_response_for_storage(response), conversation_id=str(current.pk),
                  revision=current.revision, request_id=str(request_id))
    if order_page is not None:
        result['order_display_boundary'] = 'replace' if order_page.get('ids') else 'invalidate'
    turn = SupportTurn.objects.create(conversation=current, user=user, request_id=request_id, request_hash=request_hash,
                               sequence=current.revision, user_text=redact(message), answer=result['answer'],
                               intent=result['intent'], response=result)
    if getattr(settings, 'SUPPORT_TASK_STATE_ENABLED', False):
        from .task_repository import commit_task
        commit_task(user, current, turn, result, task_context)
        turn.response = result
        turn.save(update_fields=['response'])
    # Durable same-database outbox; extraction happens only after this commits.
    # This is separate from the independent recommendation task state above.
    if getattr(settings, 'SUPPORT_AUTO_PROFILE_ENABLED', False):
        from ai_storage.profile_service import enqueue_chat
        enqueue_chat(turn, source_at=profile_source_at)
    if order_page is not None:
        from .order_page import publish
        transaction.on_commit(lambda: publish(user.pk, current.pk, current.revision, order_page))
    checkpoint()
    return result
