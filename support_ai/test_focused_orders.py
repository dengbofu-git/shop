"""Contracts for bounded order summaries; no business database required."""
from django.test import SimpleTestCase, TestCase
from unittest.mock import patch
import json
import uuid
from pydantic import ValidationError

from .order_contracts import OrderQuery, OrderQueryData, OrderSelector, rule_order_query


class FocusedOrderContractTests(SimpleTestCase):
    def test_old_paging_parameters_and_all_selector_are_rejected(self):
        for value in ({'page': 'next'}, {'selector': {'type': 'all'}}):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                OrderQuery.model_validate(value)

    def test_date_only_query_is_recent_summary(self):
        query = rule_order_query('查看2026-11-01至2026-11-03的订单')
        self.assertEqual(query.selector.type, 'recent')
        self.assertEqual(query.filters.created_date.start, '2026-11-01')
        self.assertNotIn('page', query.model_dump())

    def test_display_position_cannot_address_an_unshown_fourth_order(self):
        with self.assertRaises(ValidationError):
            OrderSelector(type='position', position=4)

    def test_result_rejects_old_cursor_and_counts(self):
        for field, value in (('has_more', False), ('next_cursor', 'old'),
                             ('total_count', 10), ('page_offset', 0), ('snapshot_at', 'old')):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                OrderQueryData(answer='摘要', **{field: value})

    def test_event_date_is_not_silently_interpreted_as_creation_date(self):
        for message in ('这笔订单昨天发货了吗', '这笔订单昨天发过货吗', '这笔订单昨天付过款吗', '昨天没有发货吗'):
            with self.subTest(message=message), self.assertRaises(ValueError):
                rule_order_query(message)


class FocusedNavigationEndpointTests(TestCase):
    def setUp(self):
        from users.models import UserProfile
        from tea_saas.utils import jwt_encode
        self.user = UserProfile.objects.create(username='focusbuyer', user_type='customer', is_active=True)
        self.headers = {'HTTP_AUTHORIZATION': 'Bearer ' + jwt_encode({'id': self.user.pk}),
                        'HTTP_X_SUPPORT_CONTRACT': 'focused-query-v1'}

    def post(self, body, headers=None):
        return self.client.post('/v1/support/chat/', json.dumps(body), content_type='application/json',
                                **(self.headers if headers is None else headers))

    def test_missing_contract_is_rejected_before_creating_any_conversation(self):
        from .models import SupportConversation
        response = self.post({'message': '查看全部订单'}, {'HTTP_AUTHORIZATION': self.headers['HTTP_AUTHORIZATION']})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['error_code'], 'SUPPORT_CONTRACT_CHANGED')
        self.assertFalse(response.json()['retryable'])
        self.assertEqual(SupportConversation.objects.count(), 0)

    def test_pure_navigation_needs_no_model_mcp_or_business_query_and_replays_once(self):
        from .models import SupportTurn
        body = {'message': '查看全部订单', 'request_id': str(uuid.uuid4())}
        with patch('support_ai.views.AgentDataAccess', side_effect=AssertionError('no MCP')):
            response = self.post(body)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['actions'], [{'type': 'navigate', 'target': 'buyer_orders'}])
            self.assertNotIn('order_result', response.json())
            self.assertEqual(self.post(body).json(), response.json())
        self.assertEqual(SupportTurn.objects.count(), 1)

    def test_deleted_conversation_does_not_silently_start_another(self):
        response = self.post({'message': '查看全部商品', 'conversation_id': str(uuid.uuid4()), 'expected_revision': 0})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['error_code'], 'CONVERSATION_NOT_FOUND')

    def test_pending_purchase_survives_a_committed_navigation_round(self):
        from .context import commit_turn
        from .contracts import RecommendationIntent
        from .semantic_planning import DialogueState
        purchase = RecommendationIntent(action='CLARIFY', required={'categories': ['白茶']},
            missing_fields=['budget_scope'], evidence=[{'field': 'required.categories', 'value': '白茶',
                                                      'source': 'CURRENT', 'quote': '白茶'}])
        saved = commit_turn(self.user, None, 0, uuid.uuid4(), 'pending-fixture', '推荐白茶',
            {'answer': '请补充预算口径', 'intent': 'recommendation',
             'dialogue_state': DialogueState(status='pending', task='recommendation', purchase=purchase,
                                            missing_fields=['budget_scope']).model_dump()})
        response = self.post({'message': '打开订单中心', 'conversation_id': saved['conversation_id'],
                              'expected_revision': saved['revision']})
        self.assertEqual(response.status_code, 200, response.content)
        state = response.json()['dialogue_state']
        self.assertEqual(state['status'], 'pending')
        self.assertEqual(state['purchase']['required']['categories'], ['白茶'])
        self.assertEqual(state['purchase']['evidence'][0]['source'], 'CONTEXT')

    def test_explicit_not_queryable_matrix_is_uniform_and_never_commits(self):
        from users.models import UserProfile
        from orders.models import OrderInfo
        from .mcp_testing import enable_synthetic_mcp
        from .models import SupportTurn
        enable_synthetic_mcp(self)
        other = UserProfile.objects.create(username='focusother', user_type='customer', is_active=True)
        for identity, owner, hidden in [('FOCUS-FOREIGN', other, False), ('FOCUS-HIDDEN', self.user, True),
                                         ('FOCUS-PERIOD', self.user, False)]:
            OrderInfo.objects.create(order_id=identity, user_profile=owner, total_amount=10,
                total_count=1, freight=0, status=1, receiver='Synthetic', address='Synthetic',
                receiver_mobile='000', tag='Test', buyer_hidden=hidden)
        messages = ['查询订单号 FOCUS-MISSING 的状态', '查询订单号 FOCUS-FOREIGN 的状态',
                    '查询订单号 FOCUS-HIDDEN 的状态', '查询订单号 FOCUS-PERIOD 在2020-01-01创建的订单状态']
        for message in messages:
            with self.subTest(message=message):
                response = self.post({'message': message})
                self.assertEqual(response.status_code, 404, response.content)
                self.assertEqual(response.json()['error_code'], 'ORDER_NOT_QUERYABLE')
        self.assertEqual(SupportTurn.objects.count(), 0)
