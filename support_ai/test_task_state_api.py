"""HTTP and SSE exercise the actual planner with synthetic product transport."""
import json
import uuid
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings

from tea_saas.utils import jwt_encode
from users.models import UserProfile
from .context import recent_context
from .mcp_testing import config
from .models import SupportConversation, SupportTask, SupportTurn
from .task_projection import public_response
from .test_semantic_planning import PlanModel
from .task_repository import load_task_context
from langchain_core.runnables import RunnableLambda
from .semantic_planning import SemanticPlan
from .streaming import StreamCancelled, frame


class GraphPlanModel(PlanModel):
    def with_structured_output(self, schema):
        if schema is SemanticPlan:
            return super().with_structured_output(schema)

        def unexpected(prompt):
            raise AssertionError('Task routing unexpectedly called another model stage')
        return RunnableLambda(unexpected)


class ProductTransport:
    def __init__(self, **kwargs):
        self.conversation = kwargs.get('conversation')
        self.audit = []
        self.remote_usage = {'calls': 0, 'input_tokens': 0, 'output_tokens': 0}

    def history(self):
        return recent_context(self.conversation)

    def call(self, tool, **kwargs):
        if tool == 'validate_categories':
            return {'data': {'valid': True}}
        if tool != 'search_products':
            raise AssertionError('Unexpected data operation')
        return {'data': {'recommendation_status': 'NO_MATCH', 'recommendations': [],
                         'answer': '暂未找到符合条件的商品。'}}

    def search(self, *args):
        raise AssertionError('Task selection must not search knowledge')

    scoped_search = search

    def notes(self):
        return []

    def close(self):
        pass


@override_settings(SUPPORT_TASK_STATE_ENABLED=True)
class TaskStateApiTests(TransactionTestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(username='taskbuyer', is_active=True)
        self.client.defaults.update(HTTP_X_SUPPORT_CONTRACT='recommendation-tasks-v1',
                                   HTTP_AUTHORIZATION='Bearer ' + jwt_encode({'id': self.user.pk}))
        self.patches = [
            patch('support_ai.views.AgentDataAccess', ProductTransport),
            patch('support_ai.views.load_agent_preferences', return_value=None),
            patch('support_ai.configuration.effective_configuration', return_value=config()),
            patch('support_ai.model_client.lazy_configured_model', return_value=None),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def post(self, message, previous=None, **extra):
        body = dict(message=message, request_id=str(uuid.uuid4()), **extra)
        if previous:
            body.update(conversation_id=previous['conversation_id'], expected_revision=previous['revision'])
        return self.client.post('/v1/support/chat/', json.dumps(body), content_type='application/json')

    def test_json_creates_task_and_history_is_read_only(self):
        response = self.post('推荐红茶')
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result['task_summary']['revision'], 1)
        self.assertEqual(SupportTask.objects.count(), 1)
        self.assertNotIn('dialogue_state', result)
        self.assertNotIn('task_update', result)
        task = SupportTask.objects.get()
        before = (task.revision, task.expires_at, SupportTurn.objects.count())
        for _ in range(2):
            data = self.client.get('/v1/support/conversations/' + result['conversation_id'] + '/').json()
            self.assertEqual(data['task_summary']['id'], str(task.pk))
            self.assertNotIn('dialogue_state', data['turns'][0]['response'])
        task.refresh_from_db()
        self.assertEqual(before, (task.revision, task.expires_at, SupportTurn.objects.count()))

    def test_sse_replay_does_not_recreate_or_reactivate_task(self):
        request_id = str(uuid.uuid4())
        body = {'message': '推荐白茶', 'request_id': request_id}
        response = self.client.post('/v1/support/chat/', json.dumps(body), content_type='application/json',
                                    HTTP_ACCEPT='text/event-stream')
        stream = b''.join(response.streaming_content).decode('utf-8')
        response.close()
        self.assertIn('event: done', stream)
        self.assertIn('task_summary', stream)
        self.assertNotIn('task_update', stream)
        self.assertNotIn('dialogue_state', stream)
        first = SupportTask.objects.get()
        repeated = self.client.post('/v1/support/chat/', json.dumps(body), content_type='application/json')
        self.assertEqual(repeated.status_code, 200, repeated.content)
        self.assertEqual(SupportTask.objects.count(), 1)
        first.refresh_from_db()
        self.assertEqual(first.revision, 1)

    def test_disconnected_request_does_not_commit_a_task_draft(self):
        def cancel_at_save(stage):
            if stage == 'saving':
                raise StreamCancelled('Synthetic disconnect before commit')
        with patch('support_ai.views.progress', side_effect=cancel_at_save):
            response = self.post('推荐红茶')
        self.assertEqual(response.status_code, 499)
        self.assertFalse(SupportTask.objects.exists())
        self.assertFalse(SupportTurn.objects.exists())

    def test_sse_frame_preserves_committed_task_identity(self):
        identity = '11111111-1111-4111-8111-111111111111'
        summary = {'id': identity, 'title': '推荐红茶', 'revision': 1, 'status': 'completed'}
        emitted = frame('done', {'task_summary': summary, 'task_directory': [summary]}).decode('utf-8')
        self.assertEqual(emitted.count(identity), 2)

    def test_invalid_cross_conversation_selection_is_rejected(self):
        first = self.post('推荐绿茶').json()
        another = self.post('推荐白茶').json()
        selected = {'task_id': first['task_summary']['id'], 'expected_revision': 1}
        response = self.post('切换推荐任务', another, task_selection=selected)
        self.assertEqual(response.status_code, 404, response.content)
        conversation = SupportConversation.objects.get(pk=another['conversation_id'])
        self.assertEqual(str(conversation.active_task_id), another['task_summary']['id'])

    def test_stale_selection_and_changed_hash_fail_without_new_turn(self):
        first = self.post('推荐红茶').json()
        stale = {'task_id': first['task_summary']['id'], 'expected_revision': 9}
        response = self.post('切换推荐任务', first, task_selection=stale)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(SupportTurn.objects.count(), 1)
        body = {'message': '切换推荐任务', 'conversation_id': first['conversation_id'],
                'expected_revision': first['revision'], 'request_id': first['request_id'],
                'task_selection': {'task_id': first['task_summary']['id'], 'expected_revision': 1}}
        conflict = self.client.post('/v1/support/chat/', json.dumps(body), content_type='application/json')
        self.assertEqual(conflict.status_code, 409)

    def test_old_client_contract_rejected_before_state_mutation(self):
        self.client.defaults['HTTP_X_SUPPORT_CONTRACT'] = 'focused-query-v1'
        response = self.post('推荐红茶')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response['X-Support-Contract'], 'recommendation-tasks-v1')
        self.assertFalse(SupportTask.objects.exists())

    def test_task_ids_survive_redaction_without_exposing_condition_sources(self):
        identity = '00000000-0000-0000-0000-138001380000'
        result = public_response({
            'task_summary': {'id': identity, 'title': '茶品推荐', 'revision': 1, 'status': 'pending',
                             'kind': 'recommendation', 'expires_at': 'private'},
            'task_directory': [],
            'dialogue_state': {'version': '2.0', 'purchase': {'evidence': ['private']}},
            'product_intent': {'required': {}, 'evidence': ['private']},
            'task_update': {'task_id': identity},
            'answer': '电话号码13800138000',
        })
        self.assertEqual(result['task_summary']['id'], identity)
        self.assertNotIn('private', str(result))
        self.assertNotIn('13800138000', result['answer'])

    def test_two_budgets_modify_selected_task_then_switch_without_product_query(self):
        def purchase(category, maximum, quote):
            conditions = {'price_basis': 'unit', 'price_max': maximum}
            proof = [{'field': 'required.price_basis', 'value': 'unit', 'source': 'CURRENT', 'quote': '每盒'},
                     {'field': 'required.price_max', 'value': maximum, 'source': 'CURRENT', 'quote': quote}]
            if category:
                conditions['categories'] = [category]
                proof.append({'field': 'required.categories', 'value': category, 'source': 'CURRENT', 'quote': category})
            return {'action': 'SEARCH', 'required': conditions, 'evidence': proof}

        def planned(message, action, task_action, intent, previous=None, target=None):
            payload = {'action': action, 'task_action': task_action, 'target_task_ref': target,
                       'standalone_question': message, 'requests': [{'kind': 'recommendation', 'quote': message}],
                       'purchase': intent}
            with patch('support_ai.model_client.lazy_configured_model', return_value=GraphPlanModel(payload)):
                response = self.post(message, previous)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()

        first = planned('推荐红茶，每盒不超过300元', 'new_request', 'create',
                        purchase('红茶', '300', '不超过300元'))
        second = planned('另外选一套白茶，每盒不超过800元', 'new_request', 'create',
                         purchase('白茶', '800', '不超过800元'), first)
        conversation = SupportConversation.objects.get(pk=first['conversation_id'])
        ctx = load_task_context(self.user, conversation, recent_context(conversation))
        ref = next(key for key, value in ctx.records.items() if str(value.id) == first['task_summary']['id'])
        third = planned('回到红茶那套，把每盒预算改成400元', 'modify', 'use',
                        purchase(None, '400', '400元'), second, ref)
        red = SupportTask.objects.get(pk=first['task_summary']['id'])
        white = SupportTask.objects.get(pk=second['task_summary']['id'])
        self.assertEqual(red.state['purchase']['required']['price_max'], '400.00')
        self.assertEqual(white.state['purchase']['required']['price_max'], '800.00')
        self.assertEqual(red.revision, 2)
        self.assertEqual(white.revision, 1)
        with patch.object(ProductTransport, 'call', side_effect=AssertionError('Switch queried products')):
            switched = self.post('切换推荐任务', third, task_selection={
                'task_id': str(white.pk), 'expected_revision': white.revision})
        self.assertEqual(switched.status_code, 200, switched.content)
        self.assertEqual(switched.json()['task_summary']['id'], str(white.pk))
        white.refresh_from_db()
        self.assertEqual(white.revision, 1)
