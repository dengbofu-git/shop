"""Task identity, provenance and atomic commits on the isolated database."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import DatabaseError, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from users.models import UserProfile
from .context import ConversationConflict, commit_turn, recent_context
from .models import SupportConversation, SupportTask, SupportTurn
from .task_repository import (TaskAccessDenied, TaskBindingError, TaskStorageError,
                              load_task_context, task_metadata)


@override_settings(SUPPORT_TASK_STATE_ENABLED=True)
class TaskRepositoryTests(TestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(username='task-buyer', is_active=True)
        self.other = UserProfile.objects.create(username='task-other', is_active=True)

    def draft(self, category='红茶', *, pending=False):
        return {'version': '1.0', 'status': 'pending' if pending else 'completed', 'task': 'recommendation',
            'request': '推荐' + category, 'purchase': {'action': 'CLARIFY' if pending else 'SEARCH',
                'required': {'categories': [category]}, 'evidence': [
                    {'field': 'required.categories', 'value': category, 'source': 'CURRENT', 'quote': category}]},
            'missing_fields': ['budget_scope'] if pending else []}

    def save(self, ctx, state, message='推荐红茶', *, request_id=None, request_hash='same', tasks=None):
        conversation = SupportConversation.objects.get(pk=ctx.conversation_id) if ctx.conversation_id else None
        return commit_turn(self.user, conversation, ctx.conversation_revision,
            request_id or uuid.uuid4(), request_hash, message,
            {'answer': '测试推荐结果', 'intent': 'recommendation', 'dialogue_state': state,
             'tasks': tasks or []}, task_context=ctx)

    def create(self, category='红茶', conversation=None):
        ctx = load_task_context(self.user, conversation, recent_context(conversation))
        ctx.bind('create')
        result = self.save(ctx, self.draft(category), '推荐' + category)
        return SupportTask.objects.get(pk=result['task_summary']['id'])

    def context(self, task):
        conversation = SupportConversation.objects.get(pk=task.conversation_id)
        return load_task_context(self.user, conversation, recent_context(conversation))

    def test_create_binds_all_current_sources_to_committed_turn_and_snapshot(self):
        task = self.create()
        conversation = task.conversation
        turn = SupportTurn.objects.get()
        self.assertEqual(conversation.active_task_id, task.pk)
        self.assertEqual(task.source_turn_id, turn.pk)
        self.assertEqual(task.last_changed_turn_id, turn.pk)
        self.assertEqual(task.state, turn.response['dialogue_state'])
        self.assertEqual(task.state['version'], '2.0')
        self.assertEqual(task.state['task_revision'], 1)
        self.assertEqual(task.state['purchase']['evidence'][0]['source'], 'CONTEXT')
        self.assertEqual(task.state['purchase']['evidence'][0]['source_id'], f'turn-{turn.pk}')
        self.assertEqual(turn.response['task_update']['revision_before'], None)

    def test_two_tasks_stay_independent_and_switch_does_not_extend_lifetime_or_revision(self):
        first = self.create()
        second = self.create('白茶', first.conversation)
        ctx = self.context(second)
        ref = next(ref for ref, record in ctx.records.items() if record.id == first.pk)
        binding = ctx.bind('use', ref)
        before = (first.revision, first.updated_at, first.expires_at)
        self.save(ctx, binding.state.model_dump(), '回到红茶那套')
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(before, (first.revision, first.updated_at, first.expires_at))
        self.assertEqual(first.conversation.active_task_id, first.pk)
        self.assertEqual(second.state['purchase']['required']['categories'], ['白茶'])

    def test_cancel_noncurrent_keeps_pointer_then_cancel_current_clears_it(self):
        first = self.create()
        second = self.create('白茶', first.conversation)
        ctx = self.context(second)
        ref = next(ref for ref, record in ctx.records.items() if record.id == first.pk)
        ctx.bind('cancel', ref)
        self.save(ctx, {}, '取消红茶那套')
        first.refresh_from_db()
        self.assertEqual(first.state['status'], 'cancelled')
        self.assertEqual(first.revision, 2)
        self.assertEqual(first.conversation.active_task_id, second.pk)
        ctx = self.context(second)
        ctx.bind('cancel')
        self.save(ctx, {}, '取消当前推荐')
        second.refresh_from_db()
        self.assertEqual(second.state['status'], 'cancelled')
        self.assertIsNone(second.conversation.active_task_id)

    def test_read_and_unrelated_turn_do_not_mutate_task_or_pointer(self):
        task = self.create()
        before = (task.revision, task.updated_at, task.expires_at, SupportTask.objects.count())
        ctx = self.context(task)
        ctx.bind('none')
        self.save(ctx, {}, '介绍一下绿茶')
        for _ in range(2):
            task_metadata(self.user, task.conversation)
            load_task_context(self.user, task.conversation, [])
        task.refresh_from_db()
        self.assertEqual(before, (task.revision, task.updated_at, task.expires_at, SupportTask.objects.count()))
        self.assertEqual(task.conversation.active_task_id, task.pk)

    def test_source_outside_recent_six_is_loaded_and_still_validated(self):
        task = self.create()
        source_turn = task.source_turn_id
        for _ in range(7):
            conversation = SupportConversation.objects.get(pk=task.conversation_id)
            commit_turn(self.user, conversation, conversation.revision, uuid.uuid4(), 'qa', '介绍绿茶',
                        {'answer': '绿茶知识', 'intent': 'question_answering'})
        conversation = SupportConversation.objects.get(pk=task.conversation_id)
        history = recent_context(conversation)
        self.assertNotIn(f'turn-{source_turn}', [row['turn_id'] for row in history])
        ctx = load_task_context(self.user, conversation, history)
        binding = ctx.bind('use')
        self.assertEqual([row['turn_id'] for row in binding.history], [f'turn-{source_turn}'])
        self.assertEqual(binding.state.purchase.required.categories, ['红茶'])

    def test_missing_or_foreign_source_refuses_continuation_without_blocking_unrelated_load(self):
        task = self.create()
        SupportTurn.objects.filter(pk=task.source_turn_id).update(user_text='没有这些条件')
        ctx = self.context(task)
        self.assertEqual(ctx.evidence_history, [])
        with self.assertRaises(TaskBindingError):
            ctx.bind('use')
        ctx.bind('create')
        self.save(ctx, self.draft('白茶'), '推荐白茶')
        self.assertEqual(SupportTask.objects.count(), 2)

    def test_expiry_is_read_only_and_cannot_be_continued(self):
        task = self.create()
        SupportTask.objects.filter(pk=task.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        ctx = self.context(task)
        self.assertIsNone(ctx.current_ref)
        with self.assertRaises(TaskBindingError):
            ctx.bind('use')
        self.assertEqual(task_metadata(self.user, task.conversation)['task_summary']['status'], 'expired')
        task.refresh_from_db()
        self.assertEqual(task.state['status'], 'completed')
        self.assertEqual(task.revision, 1)

    def test_cross_conversation_selection_is_hidden_and_stale_selection_conflicts(self):
        task = self.create()
        other_conversation = SupportConversation.objects.create(user=self.user)
        with self.assertRaises(TaskAccessDenied):
            load_task_context(self.user, other_conversation, [],
                              {'task_id': str(task.pk), 'expected_revision': 1})
        with self.assertRaises(TaskAccessDenied):
            load_task_context(self.other, task.conversation, [],
                              {'task_id': str(task.pk), 'expected_revision': 1})
        with self.assertRaises(ConversationConflict):
            load_task_context(self.user, task.conversation, [],
                              {'task_id': str(task.pk), 'expected_revision': 2})

    def test_same_request_replay_does_not_create_again_and_hash_conflicts(self):
        ctx = load_task_context(self.user, None, [])
        ctx.bind('create')
        request_id = uuid.uuid4()
        first = self.save(ctx, self.draft(), request_id=request_id)
        second = self.save(ctx, self.draft(), request_id=request_id)
        self.assertEqual(first, second)
        self.assertEqual(SupportTask.objects.count(), 1)
        self.assertEqual(SupportTurn.objects.count(), 1)
        with self.assertRaises(ConversationConflict):
            self.save(ctx, self.draft(), request_id=request_id, request_hash='different-selection')

    def test_stale_task_version_rolls_back_turn_and_conversation(self):
        task = self.create()
        ctx = self.context(task)
        binding = ctx.bind('use')
        state = dict(task.state, task_revision=2)
        SupportTask.objects.filter(pk=task.pk).update(revision=2, state=state)
        with self.assertRaises(ConversationConflict):
            self.save(ctx, binding.state.model_dump(), '再推荐一次')
        self.assertEqual(SupportTurn.objects.count(), 1)
        self.assertEqual(task.conversation.revision, 1)

    def test_final_snapshot_write_failure_rolls_back_task_turn_and_pointer(self):
        ctx = load_task_context(self.user, None, [])
        ctx.bind('create')
        original_save = SupportTurn.save

        def failing_save(instance, *args, **kwargs):
            if kwargs.get('update_fields') == ['response']:
                raise DatabaseError('synthetic final snapshot failure')
            return original_save(instance, *args, **kwargs)

        with patch.object(SupportTurn, 'save', failing_save), self.assertRaises(DatabaseError):
            self.save(ctx, self.draft())
        self.assertEqual(SupportTurn.objects.count(), 0)
        self.assertEqual(SupportTask.objects.count(), 0)
        self.assertEqual(SupportConversation.objects.count(), 0)

    def test_failed_recommendation_cannot_persist_completed_task_in_mixed_result(self):
        for status in ('error', 'skipped'):
            ctx = load_task_context(self.user, None, [])
            ctx.bind('create')
            response = self.save(ctx, self.draft(), tasks=[{'tool': 'recommend_products', 'status': status},
                                                         {'tool': 'search_knowledge', 'status': 'success'}])
            conversation = SupportConversation.objects.get(pk=response['conversation_id'])
            next_context = load_task_context(self.user, conversation, recent_context(conversation))
            self.assertEqual(response['dialogue_state']['status'], 'idle')
            self.assertFalse(next_context.records)
            self.assertIsNone(next_context.current_ref)
        self.assertEqual(SupportTask.objects.count(), 0)
        self.assertFalse(SupportConversation.objects.exclude(active_task_id=None).exists())

    def test_failed_mixed_recommendation_restores_existing_task_snapshot_and_focus(self):
        original = self.create()
        before = (original.state, original.revision, original.updated_at, original.expires_at)
        for status in ('error', 'skipped'):
            ctx = self.context(original)
            ctx.bind('create')
            response = self.save(ctx, self.draft('白茶'), '推荐白茶', tasks=[
                {'tool': 'recommend_products', 'status': status},
                {'tool': 'search_knowledge', 'status': 'success'}])
            self.assertEqual(response['dialogue_state'], original.state)
            self.assertEqual(response['tasks'][1]['status'], 'success')
            self.assertEqual(response['answer'], '测试推荐结果')
            next_context = self.context(original)
            self.assertEqual(next_context.active_task_id, original.pk)
            self.assertEqual(next_context.active_state.purchase.required.categories, ['红茶'])
        original.refresh_from_db()
        self.assertEqual(before, (original.state, original.revision, original.updated_at, original.expires_at))
        self.assertEqual(SupportTask.objects.count(), 1)

    def test_generated_uuid_that_resembles_phone_is_preserved_in_row_and_snapshot(self):
        task_id = uuid.UUID('12345678-1234-4123-8123-13800138000a')
        ctx = load_task_context(self.user, None, [])
        with patch('support_ai.task_repository.uuid.uuid4', return_value=task_id):
            ctx.bind('create')
        self.save(ctx, self.draft())
        task = SupportTask.objects.get(pk=task_id)
        self.assertEqual(task.state['task_id'], str(task_id))
        self.assertEqual(SupportTurn.objects.get().response['dialogue_state']['task_id'], str(task_id))
        self.assertEqual(self.context(task).active_task_id, task_id)

    def test_row_schema_and_revision_disagreement_is_a_storage_failure(self):
        task = self.create()
        SupportTask.objects.filter(pk=task.pk).update(revision=2)
        with self.assertRaises(TaskStorageError):
            self.context(task)

    def test_valid_legacy_snapshot_is_promoted_only_by_successful_continuation(self):
        with override_settings(SUPPORT_TASK_STATE_ENABLED=False):
            result = commit_turn(self.user, None, 0, uuid.uuid4(), 'legacy', '推荐红茶',
                {'answer': '推荐结果', 'intent': 'recommendation', 'dialogue_state': self.draft()})
        conversation = SupportConversation.objects.get(pk=result['conversation_id'])
        ctx = load_task_context(self.user, conversation, recent_context(conversation))
        self.assertEqual(SupportTask.objects.count(), 0)
        binding = ctx.bind('use')
        self.assertEqual(binding.operation, 'create')
        self.save(ctx, binding.state.model_dump(), '继续推荐')
        task = SupportTask.objects.get()
        self.assertEqual(task.source_turn_id, SupportTurn.objects.order_by('sequence').first().pk)
        self.assertLessEqual(task.expires_at, task.source_turn.created_at + timedelta(hours=24))

    def test_disabled_loader_does_not_query_task_storage(self):
        task = self.create()
        conversation = task.conversation
        with override_settings(SUPPORT_TASK_STATE_ENABLED=False), self.assertNumQueries(0):
            ctx = load_task_context(self.user, conversation, [])
            metadata = task_metadata(self.user, conversation)
        self.assertFalse(ctx.records)
        self.assertEqual(metadata['task_directory'], [])

    def test_expired_source_does_not_refresh_when_the_task_itself_is_recent(self):
        task = self.create()
        SupportTurn.objects.filter(pk=task.source_turn_id).update(created_at=timezone.now() - timedelta(hours=25))
        ctx = self.context(task)
        with self.assertRaises(TaskBindingError):
            ctx.bind('use')
        task.refresh_from_db()
        self.assertEqual(task.revision, 1)

    def test_derived_budget_scope_keeps_both_real_sources_after_recent_window_moves(self):
        ctx = load_task_context(self.user, None, [])
        ctx.bind('create')
        draft = self.draft(pending=True)
        draft['purchase']['required'].update(price_max='300.00', price_basis='unknown', currency='CNY')
        draft['purchase']['evidence'].extend([
            {'field': 'required.price_max', 'value': '300.00', 'source': 'CURRENT', 'quote': '300元'},
            {'field': 'required.currency', 'value': 'CNY', 'source': 'CURRENT', 'quote': '300元'},
        ])
        first = self.save(ctx, draft, '推荐300元的红茶')
        task = SupportTask.objects.get(pk=first['task_summary']['id'])
        first_turn = task.source_turn_id
        expiry = task.expires_at
        ctx = self.context(task)
        binding = ctx.bind('use')
        resolved = binding.state.model_dump()
        resolved.update(status='completed', missing_fields=[])
        resolved['purchase']['action'] = 'SEARCH'
        resolved['purchase']['required'].update(price_max=None, budget_max='300.00', price_basis='total')
        for evidence in resolved['purchase']['evidence']:
            if evidence['field'] == 'required.price_max':
                evidence['field'] = 'required.budget_max'
        resolved['purchase']['evidence'].append({'field': 'required.price_basis', 'value': 'total',
            'source': 'CURRENT', 'quote': '总的', 'context_turn_id': f'turn-{first_turn}'})
        self.save(ctx, resolved, '总的')
        task.refresh_from_db()
        interpretation_turn = task.last_changed_turn_id
        for _ in range(7):
            conversation = SupportConversation.objects.get(pk=task.conversation_id)
            commit_turn(self.user, conversation, conversation.revision, uuid.uuid4(), 'qa', '介绍绿茶',
                        {'answer': '绿茶知识', 'intent': 'question_answering'})
        ctx = self.context(task)
        binding = ctx.bind('use')
        self.assertEqual({row['turn_id'] for row in binding.history},
                         {f'turn-{first_turn}', f'turn-{interpretation_turn}'})
        self.assertEqual(binding.state.purchase.required.price_basis, 'total')
        scope = next(item for item in binding.state.purchase.evidence if item.field == 'required.price_basis')
        self.assertEqual(scope.source_id, f'turn-{interpretation_turn}')
        self.assertEqual(scope.context_turn_id, f'turn-{first_turn}')
        self.save(ctx, binding.state.model_dump(), '还是这套')
        task.refresh_from_db()
        self.assertEqual(task.expires_at, expiry)
        self.assertEqual(task.revision, 2)

    def test_named_old_candidate_is_bounded_and_not_automatically_selected(self):
        old = self.create('红茶')
        latest = old
        for _ in range(6):
            latest = self.create('白茶', SupportConversation.objects.get(pk=old.conversation_id))
        conversation = SupportConversation.objects.get(pk=old.conversation_id)
        normal = load_task_context(self.user, conversation, [])
        self.assertNotIn(old.pk, [record.id for record in normal.records.values()])
        named = load_task_context(self.user, conversation, [], message='回到红茶那套')
        self.assertIn(old.pk, [record.id for record in named.records.values()])
        self.assertEqual(named.active_task_id, latest.pk)
        self.assertEqual(named.records[named.current_ref].id, latest.pk)
        self.assertTrue(named.directory_truncated)
        self.assertLessEqual(len(named.directory), 5)


@override_settings(SUPPORT_TASK_STATE_ENABLED=True)
class TaskCommitConcurrencyTests(TransactionTestCase):
    def test_parallel_creates_at_the_same_session_revision_allow_only_one_commit(self):
        user = UserProfile.objects.create(username='task-race', is_active=True)
        conversation = SupportConversation.objects.create(user=user)
        contexts = [load_task_context(user, conversation, []) for _ in range(2)]
        for context in contexts:
            context.bind('create')
        barrier = Barrier(2)

        def submit(context):
            try:
                barrier.wait(timeout=5)
                commit_turn(user, conversation, 0, uuid.uuid4(), 'parallel', '推荐红茶',
                    {'answer': '推荐结果', 'intent': 'recommendation', 'dialogue_state': {
                        'version': '1.0', 'status': 'completed', 'task': 'recommendation', 'request': '推荐红茶',
                        'purchase': {'action': 'SEARCH', 'required': {'categories': ['红茶']}, 'evidence': [
                            {'field': 'required.categories', 'value': '红茶', 'source': 'CURRENT', 'quote': '红茶'}]}}},
                    task_context=context)
                return 'committed'
            except ConversationConflict:
                return 'conflict'
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = [executor.submit(submit, context) for context in contexts]
            results = [future.result(timeout=15) for future in pending]
        self.assertCountEqual(results, ['committed', 'conflict'])
        self.assertEqual(SupportTask.objects.count(), 1)
        self.assertEqual(SupportTurn.objects.count(), 1)
        conversation.refresh_from_db()
        self.assertEqual(conversation.revision, 1)
        self.assertEqual(conversation.active_task_id, SupportTask.objects.get().pk)
