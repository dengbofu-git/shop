"""Owned, committed recommendation tasks and their bounded source records."""
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Q
from django.utils import timezone

from .contracts import validate_recommendation_intent
from .models import SupportConversation, SupportTask, SupportTurn
from .pii import redact, redact_value
from .task_binding import TaskBindingError
from tea_saas.currency import money


MAX_TASKS = 5
MAX_DIRECTORY_CHARS = 4000
MAX_SOURCE_TURNS = 6
MAX_SOURCE_CHARS = 6000
MAX_TITLE_SCAN = 50
TASK_LIFETIME = timedelta(hours=24)


class TaskStorageError(DatabaseError):
    """Invalid committed identity is a storage failure, not an empty task."""


class TaskAccessDenied(TaskBindingError):
    """An unknown selected identity never reveals another owner's task."""


class TaskEvidenceUnavailable(TaskBindingError):
    """A formerly valid task needs renewed confirmation, without losing facts."""


def enabled():
    return getattr(settings, 'SUPPORT_TASK_STATE_ENABLED', False)


def _state(value):
    from .semantic_planning import DialogueState
    return DialogueState.model_validate(value)


def _idle():
    from .semantic_planning import DialogueState
    return DialogueState()


def _source_id(value):
    match = re.fullmatch(r'turn-([1-9]\d*)', str(value or ''))
    if not match:
        raise TaskBindingError('任务条件来源无效，请重新确认需求。')
    return int(match[1])


def _source_ids(state):
    ids = set()
    for evidence in state.purchase.evidence if state.purchase else []:
        if evidence.source == 'CURRENT':
            raise TaskStorageError('Committed task contains unbound evidence')
        if evidence.source == 'CONTEXT':
            ids.add(_source_id(evidence.source_id))
            if evidence.context_turn_id:
                ids.add(_source_id(evidence.context_turn_id))
    return ids


def _project_source(turn):
    """Keep source words and the application's budget interpretation, not facts."""
    text = redact(turn.user_text)
    item = {'turn_id': f'turn-{turn.pk}', 'user_text': text,
            'assistant_text': redact(turn.answer)[:240], 'intent': turn.intent}
    raw = turn.response.get('dialogue_state') or {}
    if raw.get('task') == 'recommendation' and raw.get('status') == 'pending':
        # The scope checker needs only the fact that this committed turn asked
        # for the slot. Full condition provenance comes from the target state.
        item['dialogue_state'] = {'task': 'recommendation', 'status': 'pending',
            'missing_fields': raw.get('missing_fields', []), 'purchase': {}}
    purchase = turn.response.get('product_intent') or raw.get('purchase') or {}
    annotations = []
    for evidence in purchase.get('evidence', []):
        own_source = (evidence.get('source') == 'CURRENT' or
                      (evidence.get('source') == 'CONTEXT' and evidence.get('source_id') == item['turn_id']))
        if (own_source and evidence.get('field') == 'required.price_basis'
                and evidence.get('value') in ('unit', 'total') and evidence.get('quote') == text
                and evidence.get('context_turn_id')):
            annotations.append({key: evidence[key] for key in ('field', 'value', 'quote', 'context_turn_id')})
    if annotations:
        item['budget_scope_evidence'] = annotations[:1]
    return item


def _source_history(user_id, conversation_id, state, extra_ids=()):
    ids = _source_ids(state) | {pk for pk in extra_ids if pk is not None}
    if len(ids) > MAX_SOURCE_TURNS:
        raise TaskEvidenceUnavailable('这项需求涉及的历史条件较多，请重新确认必要条件。')
    turns = list(SupportTurn.objects.filter(pk__in=ids, user_id=user_id, conversation_id=conversation_id,
        created_at__gte=timezone.now() - TASK_LIFETIME).order_by('sequence'))
    if len(turns) != len(ids) or any(turn.response.get('compliance_blocked') for turn in turns):
        raise TaskEvidenceUnavailable('这项需求的部分条件已失效，请重新确认。')
    history = [_project_source(turn) for turn in turns]
    if len(json.dumps(history, ensure_ascii=False)) > MAX_SOURCE_CHARS:
        raise TaskEvidenceUnavailable('这项需求的历史依据较长，请重新确认必要条件。')
    return history, turns


def _verify_sources(state, history):
    if not state.purchase:
        return
    # MEMORY is ranking only and is rechecked against current saved preferences
    # by the planner. It never establishes a task's hard conditions.
    memory_evidence = [item for item in state.purchase.evidence if item.source == 'MEMORY']
    memory = None
    if memory_evidence:
        memory_ids = {item.source_id for item in memory_evidence}
        if len(memory_ids) != 1 or not next(iter(memory_ids)):
            raise TaskStorageError('Invalid task preference identity')
        preferences = {'categories': [], 'brands': [], 'keywords': []}
        for item in memory_evidence:
            if not item.field.startswith('preferred.') or item.quote != item.value:
                raise TaskStorageError('Memory cannot establish task requirements')
            preferences[item.field.split('.')[1]].append(item.value)
        memory = {'id': next(iter(memory_ids)), 'preferences': preferences}
    try:
        validate_recommendation_intent(state.purchase.model_copy(deep=True), '', history, memory, branch_rules=False)
    except ValueError as exc:
        raise TaskEvidenceUnavailable('这项需求的条件无法核实，请重新确认。') from exc


def _row_state(row):
    try:
        state = _state(row.state)
    except ValueError as exc:
        raise TaskStorageError('Invalid committed task state') from exc
    if (state.version != '2.0' or str(state.task_id) != str(row.pk)
            or state.task_revision != row.revision or state.task != row.kind or state.status == 'idle'):
        raise TaskStorageError('Committed task identity does not match its row')
    return state


def task_title(state):
    """Display current confirmed conditions without copying the original question."""
    if not state.purchase:
        return '茶品推荐'
    hard = state.purchase.required
    label = (redact('、'.join(hard.categories[:3]))[:40] or '茶品') + '推荐'
    if hard.price_basis == 'total':
        scope, minimum, maximum = '总预算', hard.budget_min, hard.budget_max
    else:
        scope = '单价' if hard.price_basis == 'unit' else '预算'
        minimum, maximum = hard.price_min, hard.price_max
    if minimum is None and maximum is None:
        return label
    amount = money(maximum if maximum is not None else minimum, hard.currency)
    if minimum is not None and maximum is not None and minimum != maximum:
        amount = money(minimum, hard.currency) + '–' + amount
    elif maximum is None:
        amount += '起'
    if hard.price_basis == 'unknown':
        amount += '（口径待确认）'
    return (label + ' · ' + scope + amount)[:80]


def _summary(row, state):
    return {'id': str(row.pk), 'title': task_title(state), 'kind': row.kind,
            'revision': row.revision, 'status': 'expired' if row.expires_at <= timezone.now() else state.status,
            'expires_at': row.expires_at.isoformat()}


@dataclass
class TaskRecord:
    state: object
    id: uuid.UUID
    revision: int
    expires_at: object
    title: str
    user_id: int
    conversation_id: object
    source_turn_id: int | None = None
    last_changed_turn_id: int | None = None
    is_legacy: bool = False
    _history: list | None = None

    @property
    def history(self):
        if self._history is None:
            self._history, _ = _source_history(self.user_id, self.conversation_id, self.state,
                (self.source_turn_id, self.last_changed_turn_id))
            _verify_sources(self.state, self._history)
        return self._history


@dataclass
class TaskBinding:
    operation: str
    id: uuid.UUID | None
    revision: int | None
    state: object
    history: list
    conversation_id: object
    conversation_revision: int
    expires_at: object = None
    migrated_from_turn_id: int | None = None

    def __iter__(self):
        yield self.state
        yield self.history


@dataclass
class TaskContext:
    user_id: int | None = None
    conversation_id: object = None
    conversation_revision: int = 0
    directory: list = field(default_factory=list)
    records: dict = field(default_factory=dict)
    current_ref: str | None = None
    active_task_id: object = None
    active_state: object = field(default_factory=_idle)
    binding: TaskBinding | None = None
    directory_truncated: bool = False
    selection: dict | None = None
    recent_history: list = field(default_factory=list)

    @property
    def truncated(self):
        return self.directory_truncated

    @property
    def evidence_history(self):
        if self.binding:
            return self.binding.history
        return []

    def bind(self, operation, ref=None):
        if operation in ('none', 'clarify'):
            self.binding = None
            return None
        if operation not in ('create', 'use', 'cancel'):
            raise TaskBindingError('不支持的任务操作。')
        if operation == 'create':
            if ref is not None:
                raise TaskBindingError('新需求不能指定旧任务。')
            binding = TaskBinding('create', uuid.uuid4(), 1, _idle(), self.recent_history, self.conversation_id,
                                  self.conversation_revision, timezone.now() + TASK_LIFETIME)
        else:
            record = self.records.get(ref or self.current_ref)
            if record is None:
                raise TaskBindingError('这项需求已无法继续，请重新确认。')
            if record.expires_at <= timezone.now() or record.state.status not in ('pending', 'completed'):
                raise TaskEvidenceUnavailable('这项需求已无法继续，请重新确认。')
            binding = TaskBinding('create' if record.is_legacy else operation, record.id, record.revision,
                record.state.model_copy(deep=True), record.history, self.conversation_id,
                self.conversation_revision, record.expires_at,
                record.last_changed_turn_id if record.is_legacy else None)
            if record.is_legacy and operation == 'cancel':
                # Cancelling an unpromoted legacy snapshot clears the focus in
                # this turn without creating a cancelled task as a side effect.
                binding.operation = 'none'
        self.binding = binding
        return binding


def _owned_rows(user, conversation):
    if conversation is None:
        return []
    if conversation.user_id != user.pk:
        raise TaskAccessDenied('无法读取这项咨询。')
    rows = list(SupportTask.objects.filter(conversation_id=conversation.pk, conversation__user_id=user.pk)
                .order_by('-updated_at', '-id')[:MAX_TASKS + 1])
    active_id = conversation.active_task_id
    if active_id and not any(row.pk == active_id for row in rows[:MAX_TASKS]):
        active = SupportTask.objects.filter(pk=active_id, conversation_id=conversation.pk,
                                            conversation__user_id=user.pk).first()
        if active is None:
            raise TaskStorageError('Active task belongs to another conversation')
        rows.insert(0, active)
    return rows


def task_metadata(user, conversation):
    if not enabled():
        return {'task_summary': None, 'task_directory': [], 'task_directory_truncated': False}
    rows = _owned_rows(user, conversation)
    summaries = [_summary(row, _row_state(row)) for row in rows[:MAX_TASKS]]
    active_id = getattr(conversation, 'active_task_id', None)
    summary = next((item for item in summaries if item['id'] == str(active_id)), None)
    return {'task_summary': summary, 'task_directory': summaries,
            'task_directory_truncated': len(rows) > MAX_TASKS}


def _named_candidates(user, conversation, message, rows):
    if conversation is None or not message:
        return rows
    text = redact(message)[:1000]
    quoted = re.findall(r'[“"「『]([^”"」』\n]{2,80})[”"」』]', text)
    terms = quoted or (re.findall(r'乌龙茶|红茶|绿茶|白茶|黄茶|黑茶', text)
                      if re.search(r'回到|切换|那套|之前|旧的|原来|更早|那项', text) else [])
    if not terms:
        return rows
    query = Q()
    for term in list(dict.fromkeys(terms))[:5]:
        query |= Q(title__contains=term) | Q(state__request__icontains=term)
    owned = SupportTask.objects.filter(conversation=conversation, conversation__user_id=user.pk,
        expires_at__gt=timezone.now(), state__status__in=['pending', 'completed']).order_by('-updated_at', '-id')
    matches = list(owned.filter(query)[:MAX_TASKS + 1])
    if quoted:
        # Old rows may still store a first-question title. Match their projected
        # current titles without mutating those rows or widening model context.
        projected = [row for row in owned[:MAX_TITLE_SCAN] if task_title(_row_state(row)) in quoted]
        matches = projected + matches
    active = [row for row in rows if row.pk == conversation.active_task_id]
    ordered = []
    for row in [*active, *matches, *rows]:
        if not any(previous.pk == row.pk for previous in ordered):
            ordered.append(row)
    return ordered


def load_task_context(user, conversation, history, selection=None, message=None):
    ctx = TaskContext(user_id=user.pk, conversation_id=getattr(conversation, 'pk', None),
        conversation_revision=getattr(conversation, 'revision', 0), selection=selection, recent_history=list(history))
    if not enabled():
        return ctx
    rows = _named_candidates(user, conversation, message, _owned_rows(user, conversation))
    ctx.directory_truncated = len(rows) > MAX_TASKS
    ctx.active_task_id = getattr(conversation, 'active_task_id', None)
    for row in rows[:MAX_TASKS]:
        state = _row_state(row)
        ref = f'T{len(ctx.records) + 1}'
        summary = _summary(row, state)
        if summary['status'] not in ('pending', 'completed'):
            continue
        record = TaskRecord(state, row.pk, row.revision, row.expires_at, summary['title'], user.pk,
                            conversation.pk, row.source_turn_id, row.last_changed_turn_id)
        entry = {'ref': ref, 'title': summary['title'], 'status': summary['status'], 'kind': row.kind}
        if state.purchase:
            entry['conditions'] = state.purchase.required.model_dump(exclude_none=True, exclude_defaults=True)
        if len(json.dumps([*ctx.directory, entry], ensure_ascii=False)) > MAX_DIRECTORY_CHARS:
            ctx.directory_truncated = True
            break
        ctx.records[ref] = record
        ctx.directory.append(entry)
        if row.pk == ctx.active_task_id:
            ctx.current_ref = ref
    if not rows and history and conversation is not None:
        _legacy_context(ctx, history)
    if selection:
        try:
            selected_id = uuid.UUID(str(selection['task_id']))
        except (KeyError, TypeError, ValueError) as exc:
            raise TaskBindingError('任务选择无效，请重新选择。') from exc
        ref = next((ref for ref, record in ctx.records.items() if record.id == selected_id), None)
        if ref is None:
            row = SupportTask.objects.filter(pk=selected_id, conversation_id=conversation.pk,
                                             conversation__user_id=user.pk).first() if conversation else None
            if row is None:
                raise TaskAccessDenied('这项需求已无法选择。')
            state = _row_state(row)
            if row.expires_at <= timezone.now() or state.status not in ('pending', 'completed'):
                raise TaskEvidenceUnavailable('这项需求已无法继续，请重新确认。')
            ref = 'T1'
            title = task_title(state)
            ctx.records = {ref: TaskRecord(state, row.pk, row.revision, row.expires_at, title,
                user.pk, conversation.pk, row.source_turn_id, row.last_changed_turn_id)}
            ctx.directory = [{'ref': ref, 'title': title, 'status': state.status, 'kind': row.kind}]
            ctx.directory_truncated = True
        record = ctx.records[ref]
        if selection.get('expected_revision') != record.revision:
            from .context import ConversationConflict
            raise ConversationConflict('任务已更新，请重新选择后再提交')
        ctx.current_ref = ref
    if ctx.current_ref:
        record = ctx.records[ctx.current_ref]
        ctx.active_state = record.state.model_copy(deep=True)
    return ctx


def _legacy_context(ctx, history):
    latest = history[-1]
    raw = latest.get('dialogue_state') or {}
    if raw.get('version', '1.0') != '1.0' or raw.get('task') != 'recommendation':
        return
    state = _state(raw)
    if state.status not in ('pending', 'completed'):
        return
    source_id = _source_id(latest['turn_id'])
    try:
        sources, turns = _source_history(ctx.user_id, ctx.conversation_id, state, (source_id,))
        _verify_sources(state, sources)
    except TaskBindingError:
        return
    record = TaskRecord(state, uuid.uuid4(), 1, min(turn.created_at for turn in turns) + TASK_LIFETIME,
        task_title(state), ctx.user_id, ctx.conversation_id,
        source_id, source_id, True, sources)
    ctx.records['T1'] = record
    ctx.directory.append({'ref': 'T1', 'title': record.title, 'status': state.status, 'kind': 'recommendation'})
    ctx.current_ref = 'T1'


def _bound_state(raw, task_id, revision):
    value = dict(raw, version='2.0', task_id=str(task_id), task_revision=revision, task='recommendation')
    return _state(value)


def _serialize_state(state):
    value = redact_value(state.model_dump())
    # UUIDs are generated and validated by the application. Numeric segments
    # can resemble phone/card values to text detectors, but are not contacts.
    value['task_id'] = state.task_id
    return value


def _bind_current(state, turn):
    if state.purchase:
        for item in state.purchase.evidence:
            if item.source == 'CURRENT':
                if item.source_id is not None or item.quote not in turn.user_text:
                    raise TaskStorageError('Current task evidence is not grounded in this turn')
                item.source, item.source_id = 'CONTEXT', f'turn-{turn.pk}'
    return state


def _changed_fields(before, after, prefix=''):
    fields = []
    for key in sorted(set(before) | set(after)):
        if key in ('version', 'task_id', 'task_revision'):
            continue
        path = f'{prefix}.{key}' if prefix else key
        if isinstance(before.get(key), dict) and isinstance(after.get(key), dict):
            fields.extend(_changed_fields(before[key], after[key], path))
        elif before.get(key) != after.get(key):
            fields.append(path)
    return fields


def _unchanged_response(user, conversation, response, *, discard_draft=False):
    raw = response.get('dialogue_state') or {}
    if discard_draft or (raw.get('version') == '2.0' and raw.get('status') != 'idle'):
        row = SupportTask.objects.filter(pk=conversation.active_task_id, conversation=conversation,
                                         conversation__user_id=user.pk).first()
        response['dialogue_state'] = (_serialize_state(_row_state(row)) if row is not None
                                      and row.expires_at > timezone.now() else _idle().model_dump())
    response.update(task_metadata(user, conversation))


def commit_task(user, conversation, turn, response, ctx):
    """Called only within commit_turn's user/conversation-locked transaction."""
    recommendation_failed = any(task.get('tool') in ('recommend_products', 'recommend_bundle')
        and task.get('status') in ('error', 'skipped') for task in response.get('tasks', []))
    if recommendation_failed:
        _unchanged_response(user, conversation, response, discard_draft=True)
        return
    binding = ctx.binding if ctx is not None else None
    if binding is None or binding.operation == 'none' or response.get('compliance_blocked'):
        _unchanged_response(user, conversation, response)
        return
    from .context import ConversationConflict
    if (ctx.user_id != user.pk or binding.conversation_id != ctx.conversation_id
            or (ctx.conversation_id is not None and ctx.conversation_id != conversation.pk)
            or binding.conversation_revision != conversation.revision - 1):
        raise ConversationConflict('任务绑定已失效，请重新读取后再提交')
    raw = response.get('dialogue_state') or {}
    successful = (raw.get('task') == 'recommendation' and raw.get('status') in ('pending', 'completed'))
    if binding.operation != 'cancel' and not successful:
        _unchanged_response(user, conversation, response)
        return
    before_active = conversation.active_task_id
    if binding.operation == 'create':
        state = _bind_current(_bound_state(raw, binding.id, 1), turn)
        history, sources = _source_history(user.pk, conversation.pk, state,
                                           (binding.migrated_from_turn_id, turn.pk))
        _verify_sources(state, history)
        expires_at = min([timezone.now() + TASK_LIFETIME, binding.expires_at,
                          *[source.created_at + TASK_LIFETIME for source in sources]])
        if expires_at <= timezone.now():
            raise ConversationConflict('任务条件已过期，请重新确认需求')
        row = SupportTask.objects.create(id=binding.id, conversation=conversation, revision=1,
            state=_serialize_state(state), title=task_title(state),
            expires_at=expires_at, source_turn_id=binding.migrated_from_turn_id or turn.pk,
            last_changed_turn=turn)
        changed, revision_before = _changed_fields({}, row.state), None
        conversation.active_task_id = row.pk
    else:
        row = SupportTask.objects.select_for_update().filter(pk=binding.id, conversation=conversation,
            conversation__user_id=user.pk).first()
        if row is None or row.revision != binding.revision:
            raise ConversationConflict('任务已更新，请重新读取后再提交')
        old = _row_state(row)
        if row.expires_at <= timezone.now() or old.status not in ('pending', 'completed'):
            raise ConversationConflict('任务已失效，请重新确认需求')
        revision_before = row.revision
        if binding.operation == 'cancel':
            state = old.model_copy(deep=True)
            state.status = 'cancelled'
            state.missing_fields = []
        else:
            state = _bind_current(_bound_state(raw, row.pk, row.revision), turn)
        changed = _changed_fields(old.model_dump(), state.model_dump())
        history, _ = _source_history(user.pk, conversation.pk, state,
            (row.source_turn_id, turn.pk if changed else row.last_changed_turn_id))
        _verify_sources(state, history)
        if changed:
            row.revision += 1
            state.task_revision = row.revision
            row.state = _serialize_state(state)
            row.title = task_title(state)
            row.last_changed_turn = turn
            row.save(update_fields=['state', 'title', 'revision', 'last_changed_turn', 'updated_at'])
        if binding.operation == 'cancel':
            if conversation.active_task_id == row.pk:
                conversation.active_task_id = None
        else:
            conversation.active_task_id = row.pk
    conversation.save(update_fields=['active_task'])
    response['dialogue_state'] = _serialize_state(state)
    response['task_update'] = {'operation': binding.operation, 'task_id': str(row.pk),
        'revision_before': revision_before, 'revision_after': row.revision,
        'active_task_before': str(before_active) if before_active else None,
        'active_task_after': str(conversation.active_task_id) if conversation.active_task_id else None,
        'changed_fields': changed}
    if binding.migrated_from_turn_id:
        response['task_update']['migrated_from_turn_id'] = binding.migrated_from_turn_id
    response.update(task_metadata(user, conversation))
