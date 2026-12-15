
from ai_storage.database import alias as ai_db_alias
import json
import uuid
from unittest.mock import patch

from django.test import TestCase
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable, RunnableLambda

from .contracts import RecommendationIntent
from .planning import FiniteIntents
from .workflow import ComplianceVerdict, DialogueResolution
from .semantic_planning import SemanticPlan
from .grounding import KnowledgeDraft, GroundingReview


class ToolModel(Runnable):
    def __init__(self, payload=None):
        self.payload = payload or {'action': 'SEARCH'}

    def with_structured_output(self, schema):
        def structured(prompt):
            text = prompt.to_messages()[-1].content
            if schema is KnowledgeDraft:
                source = json.loads(text)['evidence'][0]
                return KnowledgeDraft(claims=[{'text': source['text'], 'citations': [
                    {'source_id': source['source_id'], 'quote': source['text']}]}])
            if schema is GroundingReview:
                return GroundingReview(verdicts=[{'claim_id': row['claim_id'], 'supported': True,
                    'standalone': True, 'relevant': True} for row in json.loads(text)['claims']])
            if schema is SemanticPlan:
                message = text.split('本轮原话：')[1].split('\n')[0]
                if message == '先介绍绿茶，再推荐一款绿茶':
                    requests = [{'kind': 'question_answering', 'quote': '先介绍绿茶'},
                                {'kind': 'recommendation', 'quote': '再推荐一款绿茶', 'limit': 1}]
                else:
                    requests = [{'kind': 'recommendation', 'quote': message}]
                return SemanticPlan(action='new_request', standalone_question=message,
                                    requests=requests, purchase=self.payload)
            if schema is RecommendationIntent:
                return RecommendationIntent.model_validate(self.payload)
            if schema is DialogueResolution:
                return DialogueResolution(standalone_question=text.split('本轮：')[1].split('\n')[0],
                                          source_turn_ids=[], needs_clarification=False)
            if schema is FiniteIntents:
                return FiniteIntents(requests=[{'kind': 'clarification', 'quote': '不明确'}])
            return ComplianceVerdict(safe=True, revised_answer=text.split('待检查回复：')[-1])
        return RunnableLambda(structured)

    def invoke(self, input, config=None, **kwargs):
        return AIMessage(content='已根据本次工具证据介绍茶叶，并列出匹配商品。')


class TaskToolIntegrationTests(TestCase):
    databases = {'default', ai_db_alias()}

    def setUp(self):
        self.client.defaults['HTTP_X_SUPPORT_CONTRACT'] = 'focused-query-v1'
        from .mcp_testing import enable_synthetic_mcp
        enable_synthetic_mcp(self)
        from users.models import UserProfile
        from goods.models import Catalog, SPU, SKU
        from tea_saas.utils import jwt_encode
        self.user = UserProfile.objects.create(username='plan-buyer', password='unused', email='planner@test.invalid', phone='', is_active=True)
        self.auth = {'HTTP_AUTHORIZATION': 'Bearer ' + jwt_encode({'id': self.user.pk})}
        category = Catalog.objects.create(name='绿茶')
        merchant = UserProfile.objects.create(username='plan-seller', user_type='merchant', is_active=True)
        spu = SPU.objects.create(name='可验证绿茶', catalog=category, merchant=merchant)
        self.skus = [SKU.objects.create(name='规格' + str(i), caption='', spu=spu, price='50',
                                       cost_price='40', market_price='60', stock=10) for i in range(2)]

    def chat(self, message, payload=None, **extra):
        data = dict(message=message, request_id=str(uuid.uuid4()), **extra)
        evidence = [{'chunk_id': 1, 'source_title': '测试茶类资料', 'source_reference': 'https://example.invalid/tea',
                     'metadata': {'year': 2026}, 'text': '绿茶以加热钝化酶，随后干燥。'}]
        with patch('support_ai.model_client.configured_model', return_value=ToolModel(payload)), \
                patch('support_ai.retrieval.retrieve_knowledge', return_value=evidence):
            return self.client.post('/v1/support/chat/', data=json.dumps(data), content_type='application/json', **self.auth)

    def test_generic_category_is_range_not_false_no_match(self):
        response = self.chat('推荐茶叶', {'action': 'SEARCH', 'required': {'categories': ['茶叶']},
                             'evidence': [{'field': 'required.categories', 'value': '茶叶', 'quote': '推荐茶叶', 'source': 'CURRENT'}]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['recommendations']), 2)
        self.assertEqual(response.json()['product_intent']['required']['categories'], [])

    def test_one_product_and_dependent_live_details(self):
        response = self.chat('推荐一款绿茶，再介绍这款商品的特点')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['intents'], ['recommendation', 'product_details'])
        self.assertEqual(len(data['recommendations']), 1)
        self.assertEqual([t['status'] for t in data['tasks']], ['success', 'success'])
        self.assertEqual(data['task_plan']['steps'][1]['depends_on'], ['s1'])

    def test_knowledge_and_recommendation_both_execute_in_user_order(self):
        data = self.chat('先介绍绿茶，再推荐一款绿茶').json()
        self.assertEqual(data['intents'], ['question_answering', 'recommendation'])
        self.assertEqual([t['tool'] for t in data['tasks']], ['introduce_tea', 'recommend_products'])
        self.assertEqual(len(data['recommendations']), 1)
        self.assertTrue(data['knowledge_sources'])

    def test_unrepairable_model_provenance_clarifies_without_product_query(self):
        from .models import SupportTurn
        with patch('support_ai.mcp_backend.match_products') as query:
            response = self.chat('推荐测试品牌绿茶', {'action': 'SEARCH', 'required': {'categories': ['绿茶']}})
        query.assert_not_called()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['clarification_required'])
        self.assertFalse(data['recommendations'])
        self.assertEqual([t['tool'] for t in data['tasks']], ['ask_clarification'])
        self.assertEqual(SupportTurn.objects.count(), 1)

    def test_saved_preference_quote_is_canonicalized_only_after_owner_verification(self):
        from ai_storage.models import BuyerMemory
        from .context import saved_preferences
        BuyerMemory.objects.create(owner_id=self.user.pk, preferences={'categories': ['绿茶'], 'brands': [], 'keywords': []})
        memory = saved_preferences(self.user)
        payload = {'action': 'SEARCH', 'preferred': {'categories': ['绿茶']}, 'evidence': [
            {'field': 'preferred.categories', 'value': '绿茶', 'quote': 'categories: 绿茶', 'source': 'MEMORY', 'source_id': memory['id']}]}
        question = '请按已保存的偏好推荐一款商品'
        data = self.chat(question, payload).json()
        self.assertTrue(data['memory_used'])
        self.assertEqual(data['product_intent']['evidence'][0]['quote'], '绿茶')
        payload['evidence'][0]['source_id'] = 'another-owner-preference'
        rejected = self.chat(question, payload).json()
        self.assertTrue(rejected['clarification_required'])
        self.assertFalse(rejected['recommendations'])
        self.assertEqual([t['tool'] for t in rejected['tasks']], ['ask_clarification'])

    def test_unknown_category_requests_clarification_instead_of_no_match(self):
        data = self.chat('推荐岩茶', {'action': 'SEARCH', 'required': {'categories': ['岩茶']},
                         'evidence': [{'field': 'required.categories', 'value': '岩茶', 'quote': '推荐岩茶', 'source': 'CURRENT'}]}).json()
        self.assertEqual(data['recommendation_status'], 'CLARIFY')
        self.assertEqual(data['tasks'][0]['status'], 'needs_clarification')

    def test_exact_preference_request_uses_authenticated_record_without_model_slots(self):
        from ai_storage.models import BuyerMemory
        BuyerMemory.objects.create(owner_id=self.user.pk,
            preferences={'categories': ['绿茶'], 'brands': [], 'keywords': []})
        data = self.chat('推荐我偏好的商品', {'action': 'not-a-valid-model-action'}).json()
        self.assertEqual(data['intent_source'], 'rules')
        self.assertTrue(data['memory_used'])
        self.assertTrue(data['recommendations'])
        self.assertEqual(data['product_intent']['preferred']['categories'], ['绿茶'])
        self.assertEqual(data['product_intent']['required']['categories'], [])

    def test_missing_saved_preference_requests_details_without_product_query(self):
        with patch('support_ai.mcp_backend.match_products') as query:
            data = self.chat('推荐我偏好的商品').json()
        query.assert_not_called()
        self.assertTrue(data['clarification_required'])
        self.assertFalse(data['recommendations'])
        self.assertEqual([t['tool'] for t in data['tasks']], ['ask_clarification'])

    def test_foreign_conversation_is_rejected(self):
        from users.models import UserProfile
        from .models import SupportConversation
        other = UserProfile.objects.create(username='other-plan', password='unused', email='other@test.invalid', phone='')
        conversation = SupportConversation.objects.create(user=other)
        self.assertEqual(self.chat('推荐茶叶', conversation_id=str(conversation.pk)).status_code, 404)

    def test_order_followup_reloads_status_and_keeps_identity_private(self):
        from django.utils import timezone
        from orders.models import OrderInfo
        from .context import current_order_context
        from .models import SupportConversation
        order = OrderInfo.objects.create(order_id='ORDER-LOCAL-1', user_profile=self.user, total_amount='50',
            total_count=1, freight='0', status=1, receiver='测试', address='测试地址', receiver_mobile='13800138000', tag='')
        conversation = SupportConversation.objects.create(user=self.user, active_order_id=order.pk, active_order_at=timezone.now())
        order.status = 2
        order.save()
        message, context, selected = current_order_context(self.user, conversation, '那现在呢？')
        self.assertEqual(selected, order.pk)
        self.assertEqual(json.loads(context)[0]['order_status'], '待发货')
        self.assertNotIn(order.pk, context)
        self.assertNotIn(order.receiver_mobile, context)
        safe, _, selected = current_order_context(self.user, conversation, '订单号：ORDER-LOCAL-1')
        self.assertNotIn(order.pk, safe)
        self.assertEqual(selected, order.pk)

    def test_order_tool_reloads_live_state_and_does_not_expose_private_fields(self):
        from orders.models import OrderInfo
        from .order_contracts import prepare_order_input, rule_order_query
        from .order_queries import OrderQueryContext, query_orders
        order=OrderInfo.objects.create(order_id='ORDER-LOCAL-PRIVATE',user_profile=self.user,total_amount=50,
            total_count=1,freight=0,status=1,receiver='隐私收件人',address='Secret address',receiver_mobile='13800138000',tag='')
        safe, references=prepare_order_input('查询订单号：'+order.pk)
        context=OrderQueryContext(owner_id=self.user.pk,references=references)
        result=query_orders(rule_order_query(safe),context,safe)
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['data']['orders'][0]['order_status'],'待付款')
        OrderInfo.objects.filter(pk=order.pk).update(status=2)
        result=query_orders(rule_order_query(safe),context,safe)
        self.assertEqual(result['data']['orders'][0]['order_status'],'待发货')
        serialized=json.dumps(result,ensure_ascii=False)
        for secret in (order.pk,order.receiver,order.address,order.receiver_mobile):self.assertNotIn(secret,serialized)
        self.assertTrue(result['data']['queried_at'])

    def test_order_tool_rejects_foreign_hidden_and_unbound_selected_order(self):
        from orders.models import OrderInfo
        from users.models import UserProfile
        from .order_contracts import prepare_order_input, rule_order_query
        from .order_queries import OrderQueryContext, query_orders
        other=UserProfile.objects.create(username='order-4d5a3',is_active=True)
        order=OrderInfo.objects.create(order_id='FOREIGN-PRIVATE',user_profile=other,total_amount=50,
            total_count=1,freight=0,status=2,receiver='Test',address='Test',receiver_mobile='000',tag='')
        safe, references=prepare_order_input('查询订单号：'+order.pk)
        context=OrderQueryContext(owner_id=self.user.pk,references=references)
        result=query_orders(rule_order_query(safe),context,safe)
        self.assertEqual(result['status'],'no_match');self.assertTrue(context.not_queryable)
        OrderInfo.objects.filter(pk=order.pk).update(user_profile=self.user,buyer_hidden=True)
        context=OrderQueryContext(owner_id=self.user.pk,references=references)
        self.assertEqual(query_orders(rule_order_query(safe),context,safe)['status'],'no_match')
        context=OrderQueryContext(owner_id=self.user.pk)
        self.assertEqual(query_orders(rule_order_query('那现在呢？'),context,'那现在呢？')['status'],'needs_clarification')

    def test_simple_order_http_uses_tool_without_model_and_rejects_foreign_reference(self):
        from orders.models import OrderInfo
        from users.models import UserProfile
        OrderInfo.objects.create(order_id='HTTP-OWN-ORDER',user_profile=self.user,total_amount=50,
            total_count=1,freight=0,status=2,receiver='Test',address='Test',receiver_mobile='000',tag='')
        def no_extraction(prompt):
            raise AssertionError('Explicit order task needs no extraction')
        with patch.object(ToolModel,'invoke',side_effect=AssertionError('Order facts must not be generated')):
            with patch.object(ToolModel,'with_structured_output',return_value=RunnableLambda(no_extraction)):
                response=self.chat('查询最近一笔订单状态')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['tasks'],[{'id':'s1','tool':'get_order_status','status':'success'}])
        self.assertEqual(response.json()['order_result']['orders'][0]['order_status'],'待发货')
        other=UserProfile.objects.create(username='order-be795',is_active=True)
        OrderInfo.objects.create(order_id='HTTP-FOREIGN-ORDER',user_profile=other,total_amount=50,
            total_count=1,freight=0,status=2,receiver='Test',address='Test',receiver_mobile='000',tag='')
        response=self.chat('查询订单号：HTTP-FOREIGN-ORDER')
        self.assertEqual(response.status_code,404)

    def test_simple_slots_do_not_discard_budget_before_recommendation_verb(self):
        from .tool_services import simple_purchase_intent
        self.assertIsNone(simple_purchase_intent('预算每盒100美元，推荐绿茶', '推荐绿茶', [], None))
        history = [{'intent': 'recommendation', 'user_text': '预算每盒100美元'}]
        self.assertIsNone(simple_purchase_intent('推荐绿茶', '推荐绿茶', history, None))
