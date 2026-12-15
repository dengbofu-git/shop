"""Committed trace metadata, current task labels and owned result identities."""
import copy
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, TransactionTestCase, override_settings

from tea_saas.utils import jwt_encode
from users.models import UserProfile
from .context import commit_turn, context_from_turns, recent_context
from .mcp_client import AgentDataAccess
from .mcp_results import validate_data
from .mcp_testing import SyntheticMcpTransport, config
from .models import SupportConversation, SupportTask, SupportTurn
from .task_repository import load_task_context, task_metadata, task_title
from .test_task_state_api import ProductTransport


@override_settings(SUPPORT_TASK_STATE_ENABLED=True, SUPPORT_AUTO_PROFILE_ENABLED=False)
class CommittedTraceTests(TransactionTestCase):
    trace_id = 'a' * 21 + '13800138000'

    def setUp(self):
        self.user = UserProfile.objects.create(username='tracebuyer', is_active=True)
        self.client.defaults.update(HTTP_X_SUPPORT_CONTRACT='recommendation-tasks-v1',
            HTTP_AUTHORIZATION='Bearer ' + jwt_encode({'id': self.user.pk}))
        self.trace = self.trace_id
        self.patches = [
            patch('support_ai.views.AgentDataAccess', ProductTransport),
            patch('support_ai.views.load_agent_preferences', return_value=None),
            patch('support_ai.configuration.effective_configuration', return_value=config()),
            patch('support_ai.model_client.lazy_configured_model', return_value=None),
            patch('support_ai.workflow.fixed_result', return_value=None),
            patch('support_ai.workflow.build_graph', side_effect=self.graph),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def graph(self, *args, **kwargs):
        # This is the server-owned response metadata boundary. No provider is called.
        def invoke(state, **options):
            return {'safe_message': state['message'], 'intent': 'question_answering',
                'tool_results': [{'tool': 'introduce_tea', 'status': 'success'}],
                'response': {'answer': '联系电话13800138000；文字中的标识' + self.trace,
                    'intent': 'question_answering', 'tasks': [], 'trace_id': self.trace}}
        return SimpleNamespace(invoke=invoke)

    def post(self, *, stream=False, request_id=None):
        body = {'message': '合成追踪链路测试', 'request_id': request_id or str(uuid.uuid4())}
        options = {'HTTP_ACCEPT': 'text/event-stream'} if stream else {}
        return self.client.post('/v1/support/chat/', json.dumps(body), content_type='application/json', **options)

    def assert_committed(self, result):
        turn = SupportTurn.objects.get(request_id=result['request_id'])
        self.assertEqual(turn.response['trace_id'], self.trace_id)
        self.assertEqual(result['trace_id'], self.trace_id)
        self.assertNotIn('13800138000', result['answer'])
        self.assertNotIn('13800138000', turn.answer)
        detail = self.client.get('/v1/support/conversations/' + result['conversation_id'] + '/')
        self.assertEqual(detail.status_code, 200, detail.content)
        historical = detail.json()['turns'][0]['response']
        self.assertEqual(historical['trace_id'], self.trace_id)
        self.assertNotIn('13800138000', historical['answer'])

    def test_json_commit_history_and_idempotent_replay_preserve_trace(self):
        request_id = str(uuid.uuid4())
        response = self.post(request_id=request_id)
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_committed(response.json())
        repeated = self.post(request_id=request_id)
        self.assertEqual(repeated.json(), response.json())
        self.assertEqual(SupportTurn.objects.count(), 1)

    def test_real_sse_commit_done_and_history_preserve_trace(self):
        response = self.post(stream=True)
        emitted = b''.join(response.streaming_content).decode('utf-8')
        response.close()
        frames = [part for part in emitted.split('\n\n') if part.startswith('event: done\n')]
        self.assertEqual(len(frames), 1, emitted)
        result = json.loads(frames[0].split('\ndata: ', 1)[1])
        self.assert_committed(result)

    def test_invalid_trace_does_not_gain_a_storage_redaction_exemption(self):
        for trace in ('13800138000', 'A' * 21 + '13800138000', self.trace_id + '!'):
            self.trace = trace
            response = self.post()
            self.assertEqual(response.status_code, 200, response.content)
            value = response.json()
            turn = SupportTurn.objects.get(request_id=value['request_id'])
            self.assertNotIn('13800138000', value['trace_id'])
            self.assertNotIn('13800138000', turn.response['trace_id'])


@override_settings(SUPPORT_TASK_STATE_ENABLED=True, SUPPORT_AUTO_PROFILE_ENABLED=False,
                   SUPPORT_MCP_TRANSPORT='stdio')
class CurrentTaskMetadataTests(TestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(username='metabuyer', is_active=True)

    def create(self, amount='600', category='乌龙茶', conversation=None, products=False):
        message = f'我想买{category}，整套总预算{amount}元。'
        context = load_task_context(self.user, conversation, recent_context(conversation))
        context.bind('create')
        state = {'task': 'recommendation', 'status': 'completed', 'request': message,
            'purchase': {'action': 'SEARCH', 'required': {'categories': [category],
                'price_basis': 'total', 'budget_max': amount, 'currency': 'CNY',
                'composition': 'unspecified', 'quantity_policy': 'automatic'},
                'evidence': [{'field': field, 'value': value, 'quote': quote, 'source': 'CURRENT'}
                    for field, value, quote in (
                        ('required.categories', category, category),
                        ('required.price_basis', 'total', '整套总预算'),
                        ('required.budget_max', amount, amount + '元'),
                        ('required.currency', 'CNY', '元'))]}}
        response = {'answer': '合成推荐结果', 'intent': 'recommendation', 'dialogue_state': state,
                    'tasks': [{'tool': 'recommend_bundle', 'status': 'success'}]}
        if products:
            response['recommendations'] = [{'sku_id': 7, 'name': '100g', 'product_name': '合成乌龙茶'}]
        result = commit_turn(self.user, conversation, context.conversation_revision, uuid.uuid4(), 'synthetic',
                             message, response, task_context=context)
        return SupportTask.objects.get(pk=result['task_summary']['id'])

    def modify(self, task, amount):
        conversation = SupportConversation.objects.get(pk=task.conversation_id)
        context = load_task_context(self.user, conversation, recent_context(conversation))
        ref = next(ref for ref, record in context.records.items() if record.id == task.pk)
        state = context.bind('use', ref).state.model_dump()
        state['purchase']['required']['budget_max'] = amount
        state['purchase']['evidence'] = [item for item in state['purchase']['evidence']
                                         if item['field'] != 'required.budget_max']
        state['purchase']['evidence'].append({'field': 'required.budget_max', 'value': amount,
                                              'source': 'CURRENT', 'quote': amount + '元'})
        return commit_turn(self.user, conversation, conversation.revision, uuid.uuid4(), 'modified',
            '整套预算改为' + amount + '元', {'answer': '已调整', 'intent': 'recommendation', 'dialogue_state': state,
                'tasks': [{'tool': 'recommend_bundle', 'status': 'success'}]}, task_context=context)

    def test_actual_condition_change_updates_title_once_without_extending_ttl(self):
        task = self.create()
        before = task.expires_at
        self.assertEqual(task.title, '乌龙茶推荐 · 总预算¥600.00')
        result = self.modify(task, '450')
        task.refresh_from_db()
        self.assertEqual(result['task_summary']['title'], '乌龙茶推荐 · 总预算¥450.00')
        self.assertEqual(task.title, result['task_summary']['title'])
        self.assertEqual(task.revision, 2)
        self.assertEqual(task.expires_at, before)
        self.assertIn('600', task.state['request'])  # Original evidence question stays unchanged.

    def test_old_title_is_projected_on_get_without_database_backfill(self):
        task = self.create()
        self.modify(task, '450')
        SupportTask.objects.filter(pk=task.pk).update(title='旧标题：预算600元')
        task.refresh_from_db()
        before = (task.title, task.revision, task.updated_at, task.expires_at, SupportTurn.objects.count())
        conversation = SupportConversation.objects.get(pk=task.conversation_id)
        for _ in range(2):
            summary = task_metadata(self.user, conversation)['task_summary']
            context = load_task_context(self.user, conversation, recent_context(conversation))
            self.assertEqual(summary['title'], '乌龙茶推荐 · 总预算¥450.00')
            self.assertEqual(context.directory[0]['title'], summary['title'])
        task.refresh_from_db()
        self.assertEqual(before, (task.title, task.revision, task.updated_at, task.expires_at, SupportTurn.objects.count()))

    def test_pure_switch_does_not_write_projected_old_title_or_revision(self):
        task = self.create()
        other = self.create('250', '绿茶', task.conversation)
        SupportTask.objects.filter(pk=task.pk).update(title='首问预算600元')
        task.refresh_from_db()
        before = (task.title, task.revision, task.updated_at, task.expires_at)
        conversation = SupportConversation.objects.get(pk=other.conversation_id)
        context = load_task_context(self.user, conversation, recent_context(conversation), selection={
            'task_id': str(task.pk), 'expected_revision': task.revision})
        state = context.bind('use').state.model_dump()
        result = commit_turn(self.user, conversation, conversation.revision, uuid.uuid4(), 'switch', '切换推荐任务',
            {'answer': '已切换', 'intent': 'clarification', 'dialogue_state': state, 'tasks': []}, task_context=context)
        task.refresh_from_db()
        self.assertEqual(before, (task.title, task.revision, task.updated_at, task.expires_at))
        self.assertEqual(result['task_summary']['title'], '乌龙茶推荐 · 总预算¥600.00')

    def test_current_display_title_finds_an_old_row_outside_the_directory(self):
        target = self.create('600')
        self.modify(target, '450')
        SupportTask.objects.filter(pk=target.pk).update(title='旧标题600元')
        latest = target
        for amount in ('100','200','300','400','500','550'):
            conversation = SupportConversation.objects.get(pk=latest.conversation_id)
            latest = self.create(amount, '绿茶', conversation)
        conversation = SupportConversation.objects.get(pk=target.conversation_id)
        context = load_task_context(self.user, conversation, recent_context(conversation),
            message='回到“乌龙茶推荐 · 总预算¥450.00”')
        self.assertIn(target.pk, [row.id for row in context.records.values()])
        self.assertLessEqual(len(context.directory), 5)

    def test_committed_product_context_has_owned_result_task_identity(self):
        task = self.create(products=True)
        history = recent_context(task.conversation)
        self.assertEqual(history[0]['recommendation_task_id'], str(task.pk))
        validate_data('get_conversation_context', {'history': history})
        with patch('support_ai.mcp_client.StdioMcpTransport', SyntheticMcpTransport):
            with AgentDataAccess(config=config(), message='介绍第二款商品', owner_id=self.user.pk,
                                 conversation=task.conversation) as access:
                result = access.history()
                self.assertEqual(result[0]['recommendation_task_id'], str(task.pk))

    def test_legacy_empty_blocked_and_foreign_results_do_not_gain_task_identity(self):
        task = self.create(products=True)
        turn = SupportTurn.objects.get(pk=task.source_turn_id)
        raw = copy.deepcopy(turn.response)
        for mode in ('legacy','empty','blocked','invalid','cross_conversation','foreign'):
            SupportTask.objects.filter(pk=task.pk).update(conversation_id=turn.conversation_id)
            response = copy.deepcopy(raw)
            if mode == 'legacy':
                response['dialogue_state']['version'] = '1.0'
                response['dialogue_state'].pop('task_id')
                response['dialogue_state'].pop('task_revision')
            elif mode == 'empty':
                response.pop('recommendations')
            elif mode == 'blocked':
                response['compliance_blocked'] = True
            elif mode == 'invalid':
                response['dialogue_state']['task_id'] = 'invalid-id'
            elif mode == 'cross_conversation':
                other_conversation = SupportConversation.objects.create(user=self.user)
                SupportTask.objects.filter(pk=task.pk).update(conversation=other_conversation)
            else:
                other = UserProfile.objects.create(username='foreignmeta', is_active=True)
                foreign = SupportConversation.objects.create(user=other)
                SupportTask.objects.filter(pk=task.pk).update(conversation=foreign)
            turn.response = response
            self.assertNotIn('recommendation_task_id', context_from_turns([turn])[0], mode)

    def test_result_identity_protocol_rejects_malformed_or_unrelated_metadata(self):
        task = self.create(products=True)
        history = recent_context(task.conversation)
        for identity in ('not-a-uuid', 'AAAAAAAA-1111-4111-8111-111111111111', None, 17):
            value = copy.deepcopy(history)
            value[0]['recommendation_task_id'] = identity
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                validate_data('get_conversation_context', {'history': value})
        value = copy.deepcopy(history)
        value[0].pop('product_references')
        with self.assertRaises(ValueError):
            validate_data('get_conversation_context', {'history': value})

    def test_title_formats_explicit_currency_and_budget_scope_without_inventing_conditions(self):
        from .semantic_planning import DialogueState
        for conditions, expected in (
            ({'categories':['白茶'],'price_basis':'unit','price_max':'90','currency':'USD'}, '白茶推荐 · 单价$90.00'),
            ({'price_basis':'unknown','price_max':'600','currency':'CNY'}, '茶品推荐 · 预算¥600.00（口径待确认）'),
            ({'categories':['红茶']}, '红茶推荐')):
            state = DialogueState(task='recommendation', status='pending', purchase={'action':'CLARIFY','required':conditions})
            self.assertEqual(task_title(state), expected)
