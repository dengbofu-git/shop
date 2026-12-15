"""Selected task evidence must survive the trusted MCP process boundary."""
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from ai_storage.database import alias as ai_db_alias
from ai_storage.models import BuyerMemory
from goods.models import Catalog, SPU, SKU
from users.models import UserProfile
from .context import commit_turn, recent_context, saved_preferences
from .mcp_client import AgentDataAccess, McpServiceError
from .mcp_testing import SyntheticMcpTransport, config
from .models import SupportConversation, SupportTask, SupportTurn
from .task_repository import load_task_context


@override_settings(SUPPORT_TASK_STATE_ENABLED=True, SUPPORT_MCP_TRANSPORT='stdio')
class TaskMcpTests(TestCase):
    databases = {'default', ai_db_alias()}

    def setUp(self):
        self.user = UserProfile.objects.create(username='taskbuyer', is_active=True, user_type='customer')
        self.other = UserProfile.objects.create(username='taskother', is_active=True, user_type='customer')
        merchant = UserProfile.objects.create(username='taskshop', is_active=True, user_type='merchant')
        for category in ('红茶', '白茶'):
            catalog = Catalog.objects.create(name=category)
            spu = SPU.objects.create(name='合成' + category, catalog=catalog, merchant=merchant)
            SKU.objects.create(name='100g', spu=spu, price='20', cost_price='1', market_price='20', stock=100)
        transport = patch('support_ai.mcp_client.StdioMcpTransport', SyntheticMcpTransport)
        transport.start()
        self.addCleanup(transport.stop)

    def draft(self, category, memory=None):
        text = f'推荐{category}，整套总预算不超过300元。'
        evidence = [{'field': field, 'value': value, 'quote': quote, 'source': 'CURRENT'} for field, value, quote in (
            ('required.categories', category, category), ('required.budget_max', '300', '300元'),
            ('required.budget_mode', 'cap', '不超过'), ('required.currency', 'CNY', '300元'),
            ('required.price_basis', 'total', '整套总预算'))]
        purchase = {'action': 'SEARCH', 'required': {'categories': [category], 'budget_max': '300',
            'budget_mode': 'cap', 'currency': 'CNY', 'price_basis': 'total', 'quantity_policy': 'automatic'},
            'evidence': evidence}
        if memory:
            purchase['preferred'] = {'categories': ['绿茶']}
            evidence.append({'field': 'preferred.categories', 'value': '绿茶', 'source': 'MEMORY',
                             'source_id': memory['id'], 'quote': '绿茶'})
        return text, {'version': '1.0', 'status': 'completed', 'task': 'recommendation',
                      'request': text, 'purchase': purchase}

    def create(self, category='红茶', conversation=None, memory=None):
        if conversation is not None:
            conversation = SupportConversation.objects.get(pk=conversation.pk)
        ctx = load_task_context(self.user, conversation, recent_context(conversation))
        ctx.bind('create')
        text, state = self.draft(category, memory)
        result = commit_turn(self.user, conversation, ctx.conversation_revision, uuid.uuid4(), 'fixture', text,
            {'answer': '合成推荐', 'intent': 'recommendation', 'dialogue_state': state, 'tasks': []}, task_context=ctx)
        return SupportTask.objects.get(pk=result['task_summary']['id'])

    def access(self, conversation, message='按原条件重新推荐'):
        access = AgentDataAccess(config=config(), message=message, owner_id=self.user.pk, conversation=conversation)
        access.task_context = load_task_context(self.user, conversation, recent_context(conversation))
        self.addCleanup(access.close)
        return access

    def select(self, access, task):
        ref = next(ref for ref, row in access.task_context.records.items() if row.id == task.pk)
        return access.task_context.bind('use', ref).state.purchase.model_copy(deep=True)

    def assert_refused(self, access, intent, code):
        with self.assertRaises(McpServiceError) as caught:
            access.call('recommend_bundle', intent=intent, limit=4)
        self.assertEqual(caught.exception.code, code)

    def test_selected_task_outside_recent_history_crosses_mcp_without_active_task_leak(self):
        red = self.create()
        white = self.create('白茶', red.conversation)
        conversation = white.conversation
        for sequence in range(3, 11):
            SupportTurn.objects.create(user=self.user, conversation=conversation, sequence=sequence,
                request_id=uuid.uuid4(), request_hash='filler', user_text='介绍茶叶', answer='合成知识',
                intent='question_answering', response={})
        conversation.revision = 10
        conversation.save(update_fields=['revision'])
        access = self.access(conversation)
        history = access.history()  # Start/cache the backend session before the planner binds a task.
        self.assertNotIn(f'turn-{red.source_turn_id}', {turn['turn_id'] for turn in history})
        intent = self.select(access, red)
        before = list(SupportTask.objects.order_by('id').values('id', 'revision', 'expires_at'))
        for tool in ('search_products', 'recommend_bundle'):
            from .contracts import RecommendationIntent
            query_intent = (intent if tool == 'recommend_bundle' else RecommendationIntent(
                action='SEARCH', required={'categories': ['红茶']},
                evidence=[item for item in intent.evidence if item.field == 'required.categories']))
            result = access.call(tool, intent=query_intent, limit=4)
            self.assertEqual(result['status'], 'success', result)
            self.assertTrue(result['data']['recommendations'])
            self.assertTrue(all(item['category'] == '红茶' for item in result['data']['recommendations']))
            self.assertNotIn('task_id', access.transport.calls[-1]['arguments'])
            self.assertNotIn('task_binding', result)
        self.assertEqual(before, list(SupportTask.objects.order_by('id').values('id', 'revision', 'expires_at')))
        conversation.refresh_from_db()
        self.assertEqual(conversation.active_task_id, white.pk)

    def test_selected_task_memory_is_rechecked_against_loaded_preferences(self):
        BuyerMemory.objects.create(owner_id=self.user.pk,
            preferences={'categories': ['绿茶'], 'brands': [], 'keywords': []})
        memory = saved_preferences(self.user)
        red = self.create(memory=memory)
        white = self.create('白茶', red.conversation)
        access = self.access(white.conversation)
        intent = self.select(access, red)
        self.assert_refused(access, intent, 'INVALID_ARGUMENT')
        self.assertEqual(access.preferences(), memory)
        self.assertEqual(access.call('recommend_bundle', intent=intent, limit=4)['status'], 'success')

    def test_foreign_user_or_conversation_task_cannot_replace_selected_sources(self):
        red = self.create()
        white = self.create('白茶')
        for foreign in (red, self.create('白茶')):
            access = self.access(white.conversation)
            intent = self.select(access, white)
            with patch.object(access, '_purchase_binding', return_value={
                    'operation': 'use', 'task_id': str(foreign.pk), 'task_revision': foreign.revision,
                    'conversation_revision': white.conversation.revision, 'legacy_source_turn_id': None}):
                self.assert_refused(access, intent, 'ACCESS_DENIED')
        foreign_conversation = SupportConversation.objects.create(user=self.other)
        SupportTask.objects.filter(pk=red.pk).update(conversation=foreign_conversation)
        access = self.access(white.conversation)
        intent = self.select(access, white)
        with patch.object(access, '_purchase_binding', return_value={
                'operation': 'use', 'task_id': str(red.pk), 'task_revision': 1,
                'conversation_revision': white.conversation.revision, 'legacy_source_turn_id': None}):
            self.assert_refused(access, intent, 'ACCESS_DENIED')

    def test_changed_task_revision_does_not_fall_back_to_active_task(self):
        red = self.create()
        white = self.create('白茶', red.conversation)
        access = self.access(white.conversation)
        intent = self.select(access, red)
        state = dict(red.state, task_revision=2)
        SupportTask.objects.filter(pk=red.pk).update(revision=2, state=state)
        self.assert_refused(access, intent, 'CONVERSATION_CONFLICT')

    def test_expired_or_cancelled_task_does_not_fall_back_to_active_task(self):
        for kind in ('expired', 'cancelled'):
            red = self.create()
            white = self.create('白茶', red.conversation)
            access = self.access(white.conversation)
            intent = self.select(access, red)
            if kind == 'expired':
                SupportTask.objects.filter(pk=red.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
            else:
                SupportTask.objects.filter(pk=red.pk).update(state=dict(red.state, status='cancelled'))
            self.assert_refused(access, intent, 'INVALID_ARGUMENT')

    def test_unavailable_original_source_is_not_replaced_by_recent_white_task(self):
        red = self.create()
        white = self.create('白茶', red.conversation)
        access = self.access(white.conversation)
        intent = self.select(access, red)
        SupportTurn.objects.filter(pk=red.source_turn_id).update(created_at=timezone.now() - timedelta(hours=25))
        self.assert_refused(access, intent, 'INVALID_ARGUMENT')

    def test_unbound_task_context_cannot_run_a_product_query(self):
        red = self.create()
        access = self.access(red.conversation)
        self.assertIsNone(access.task_context.binding)
        self.assert_refused(access, access.task_context.active_state.purchase, 'ACCESS_DENIED')

    def test_new_task_uses_current_message_and_cannot_reuse_another_tasks_evidence(self):
        red = self.create()
        text, _ = self.draft('白茶')
        access = self.access(red.conversation, text)
        access.task_context.bind('create')
        # Existing owned words are still validated; creation itself does not
        # make a missing historical source valid.
        original = access.task_context.records[access.task_context.current_ref].state.purchase.model_copy(deep=True)
        original.evidence[0].source_id = 'turn-99999999'
        self.assert_refused(access, original, 'INVALID_ARGUMENT')
        from .contracts import RecommendationIntent
        current = RecommendationIntent.model_validate(self.draft('白茶')[1]['purchase'])
        result = access.call('recommend_bundle', intent=current, limit=4)
        self.assertEqual(result['status'], 'success', result)
        self.assertTrue(all(item['category'] == '白茶' for item in result['data']['recommendations']))

    def test_legacy_promotion_reloads_only_its_verified_committed_source(self):
        conversation = SupportConversation.objects.create(user=self.user, revision=1)
        text, draft = self.draft('红茶')
        SupportTurn.objects.create(user=self.user, conversation=conversation, sequence=1,
            request_id=uuid.uuid4(), request_hash='legacy', user_text=text, answer='旧推荐',
            intent='recommendation', response={'dialogue_state': draft})
        access = self.access(conversation)
        binding = access.task_context.bind('use')
        self.assertEqual(binding.operation, 'create')
        self.assertIsNotNone(binding.migrated_from_turn_id)
        result = access.call('recommend_bundle', intent=binding.state.purchase, limit=4)
        self.assertEqual(result['status'], 'success', result)
        self.assertFalse(SupportTask.objects.exists())

    def test_foreign_legacy_source_is_rejected(self):
        red = self.create()
        access = self.access(red.conversation)
        intent = self.select(access, red)
        with patch.object(access, '_purchase_binding', return_value={
                'operation': 'create', 'task_id': None, 'task_revision': None,
                'conversation_revision': red.conversation.revision, 'legacy_source_turn_id': red.source_turn_id}):
            self.assert_refused(access, intent, 'ACCESS_DENIED')

    def test_conversation_revision_in_handoff_cannot_be_substituted(self):
        red = self.create()
        access = self.access(red.conversation)
        intent = self.select(access, red)
        access.task_context.conversation_revision += 1
        self.assert_refused(access, intent, 'ACCESS_DENIED')

    @override_settings(SUPPORT_TASK_STATE_ENABLED=False)
    def test_disabled_feature_keeps_legacy_mcp_context(self):
        from .contracts import RecommendationIntent
        text, draft = self.draft('红茶')
        access = AgentDataAccess(config=config(), message=text, owner_id=self.user.pk)
        self.addCleanup(access.close)
        self.assertIsNone(access.task_context)
        result = access.call('recommend_bundle', intent=RecommendationIntent.model_validate(draft['purchase']), limit=4)
        self.assertEqual(result['status'], 'success', result)
